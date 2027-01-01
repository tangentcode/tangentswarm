"""The idle sweep (tangentswarm #250): a scripted catch-up for PRs that fell out of the loop.

Platform #835 was opened as a draft, put on the board, and never got a pre-check or a ready
mark. Platform #741 was bounced to In Progress for a conflict with main, and no worker took
it. Nothing found either one. This sweep finds them with no AI tokens. On every swarm board
(board.BOARDS; never a board with flow = "manager", tangentswarm #220), it picks:

  draft        a draft PR, open more than IDLE_HOURS, with no review (no pre-check) and
               not marked ready
  in-progress  a PR card in In Progress (a conflict bounce-back such as #741 included)

and for each one only when ALL of these are true:
  - no live Claude runs in a worktree on its branch (sanity.live_claudes)
  - no parked session (slots.json 'parked', or the swarm-park registry window of the PR)
  - no worker is on its way (a platform unstarted record, queued revive or cloud worker,
    slots.waiting; a queued or running Project 6 launch, tslaunch.in_flight; a line kept for
    a live or parked Project 6 worker, waiting_test)
  - nothing happened on the PR for IDLE_HOURS (its updatedAt)
  - the card is not in a hold column (board.HOLD_COLS: Deferred, Blocked, Discuss, Needs
    Input, Triage; tangentswarm #404), Done or Canceled, and has no blocked label
    (an intentional hold, tangentswarm #245)
  - no cloud worker has it (not_in_cloud; tangentswarm #1054). An idle cloud worker that the swarm
    started is resumed by its thread

tangentswarm #547: a parked worker is not a live worker. Platform #735, #736, #782, #821 and
#915 sat in In Progress for 5 days: each had a tmux window that ran a plain bash and a parked
session, so the rule above skipped them and nothing resumed them. So the sweep also picks:

  parked       a draft or In Progress card as above, but with a parked session: no live
               Claude, no worker on its way, idle for IDLE_HOURS (pick_parked)

Its parked session is resumed with one line that names the sweep brief (resume):
  platform     slots.queue_revive: the cascade's revive queue resumes it (claude --resume)
               when a rework slot is free
  Project 6    slots.revive_p6: the session is resumed under the Project 6 worker cap
Before the picks, parking.exited_pass records a park (the last screen and the session id,
tangentswarm #367) for each worker window whose Claude exited by itself, so that such a
window has a session to resume too.

Each other pick gets a worker with a sweep brief (BRIEF_DIR/sweep-<repo name>-<PR>.md): finish
the work, or pre-check and mark the PR ready if the work is already done. The worker start
goes through the paths the swarm already has, so the capacity and memory limits hold:
  platform     slots.start_later: an unstarted record; the cascade's start retry starts it
  Project 6    tslaunch.queue with the brief: the swarm-promoted daemon starts it

A pick is acted on once per head. When the same head is still idle and workerless
IDLE_HOURS later, it is tried again, up to MAX_TRIES times; then one GAVE_UP line names it,
so a person looks. The sweep runs from the cascade (Cascade.sweep), at most once every EVERY
seconds.

The pick order and the number of starts (tangentswarm #372): the picks start in the swarm's
cross-board order (board.cross_board_key: the methodology board first, then fast-track, then
the rest; fast-track by a label on the PR or on an issue it closes). A Project 6 pick starts
while the worker cap has a free slot (p6cap.headroom: the cap minus the live workers and the
queued launches, and what the memory and the load admit), so the sweep fills every free slot.
A platform pick starts at most MAX_STARTS per sweep (the cascade's start retry starts it).

tangentswarm #761: before the picks, a draft in In Progress or Needs Input that a dead local
test runner sent back from Merging before #752 (requeue_gone) is marked ready and moved to
Auto Review, so the Merging place runs its tests again; its worker is not revived.

Before the picks, the sweep fixes each ready (not draft) PR in In Progress, Needs Input or
Blocked (board.DRAFT_COLS; tangentswarm #266, the sanity rule not-draft). It reads the PR and
its card again first and skips the PR when either changed. Then:
  advance  In Progress, and no Codex result names the head: the worker marked a new head
           ready, so the work is done. The card goes to Auto Review, and "@codex review" is
           asked for the head (the same as a push to a ready PR in In Progress, #84).
  draft    every other one (a head that Codex has seen came back, a question in Needs Input,
           a Blocked PR): the PR becomes a draft. An In Progress draft with no worker is then
           picked as usual and gets one.

State: <alerts state dir>/sweep.json {'at': last sweep, 'prs': {'repo#n': {head, at, tries}},
'asks': {'repo#n': head of a Codex ask that failed after the move to Auto Review},
'waits': {'repo#n': {head, since, at, why, launch}}}

The waits (tangentswarm #610): a pick that waits for a free worker slot gets a record (why: the
"waits" line; at: this sweep; since: the first sweep of this unbroken wait), and so does a pick
whose start the sweep queued (launch: the [repo, n] key of its tslaunch request). The sanity
check reads them (waiting_prs): such a PR is a queue, not a fault, so it gets no no-live-claude
incident. A slot wait counts while the last sweep saw it (WAIT_FRESH), a queued launch while its
request is still in flight; neither counts once the wait is older than WAIT_MAX_HOURS: then the
sanity check reports the PR again. The "waits" line stays in the cascade log.
"""
import json
import os
import time
from datetime import datetime
from pathlib import Path

from . import board

IDLE_HOURS = float(os.environ.get('SWARM_SWEEP_IDLE_HOURS', '2'))
EVERY = int(os.environ.get('SWARM_SWEEP_EVERY', '1800'))  # s between sweeps
MAX_STARTS = int(os.environ.get('SWARM_SWEEP_MAX_STARTS', '2'))  # platform worker starts per sweep
MAX_TRIES = int(os.environ.get('SWARM_SWEEP_MAX_TRIES', '3'))  # starts per PR head
WAIT_MAX_HOURS = float(os.environ.get('SWARM_SWEEP_WAIT_MAX_HOURS', '24'))  # tangentswarm #610: a wait past it is a fault
HOLD_COLS = board.HOLD_COLS + (board.DONE, board.CANCELED)  # tangentswarm #404: Deferred, Discuss, Triage too
HOLD_LABELS = {'blocked'}
PLATFORM = board.PLATFORM_REPO
PARKED = 'parked'  # the rule of pick_parked (tangentswarm #547)

ITEMS_Q = """query($org:String!,$n:Int!,$c:String){organization(login:$org){projectV2(number:$n){
 items(first:100, after:$c, query:"is:pr is:open"){pageInfo{hasNextPage endCursor} nodes{id
  fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}
  content{__typename ...on PullRequest{number state isDraft author{__typename login} createdAt updatedAt headRefName headRefOid
   mergeable url repository{nameWithOwner} labels(first:15){nodes{name}} reviews(first:1){totalCount}
   closingIssuesReferences(first:5){nodes{number title repository{nameWithOwner} labels(first:15){nodes{name}}}}}}}}}}}"""


def state_path():
    from . import alerts
    return Path(alerts.STATE).parent / 'sweep.json'  # read at call time: tests move STATE


def load():
    try:
        d = json.loads(state_path().read_text())
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    d.setdefault('prs', {})
    return d


def save(d):
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d))
    os.replace(tmp, path)


def _ts(s):
    """Epoch seconds of a GitHub time ('2026-12-05T19:56:00Z'), or None."""
    try:
        return datetime.fromisoformat(str(s).replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        return None


def read_cards(gql, b, org=None):
    """The open PR cards of board b's repos: [{board, repo, n, col, draft, branch, head, url,
    created, updated, reviews, mergeable, labels, issues: [(number, title)], issue_labels}].
    issue_labels: the labels of the issues it closes (a fast-track label there counts).
    no_issue (tangentswarm #576): a Dependabot PR, which needs no closing issue.
    A PR of a tracking-only board that is not opted in is left out (tangentswarm #1017)."""
    from . import boards, noissue, tracking
    out, cursor = [], None
    while True:
        items = gql(ITEMS_Q, org=org or b.owner, n=b.number, c=cursor)['organization']['projectV2']['items']  # #220
        for it in items['nodes']:
            c = it.get('content') or {}
            repo = (c.get('repository') or {}).get('nameWithOwner')
            if c.get('__typename') != 'PullRequest' or c.get('state') != 'OPEN' or repo not in b.repos:
                continue
            # this query has no page marks: a card with no label here is read again (Codex on PR #1034)
            if tracking.seen_alone(gql, b, repo, c['number'], boards.route_fields(c)['review_labels'], False):
                continue
            closing = [i for i in (c.get('closingIssuesReferences') or {}).get('nodes') or []
                       if (i.get('repository') or {}).get('nameWithOwner') == repo]
            issues = [(i['number'], i.get('title') or '') for i in closing]
            issue_labels = {l['name'].lower() for i in closing for l in (i.get('labels') or {}).get('nodes') or []}
            out.append(dict(board=b.number, repo=repo, n=c['number'], col=board.column(it.get('fieldValueByName')),
                            draft=bool(c.get('isDraft')), branch=c.get('headRefName'), head=c.get('headRefOid') or '',
                            url=c.get('url') or f"https://github.com/{repo}/pull/{c['number']}",
                            created=_ts(c.get('createdAt')), updated=_ts(c.get('updatedAt')),
                            reviews=int((c.get('reviews') or {}).get('totalCount') or 0),
                            mergeable=c.get('mergeable'),
                            labels={l['name'].lower() for l in (c.get('labels') or {}).get('nodes') or []},
                            issues=issues, issue_labels=issue_labels,
                            no_issue=noissue.exempt(c)))  # tangentswarm #576
        if not items['pageInfo']['hasNextPage']:
            return out
        cursor = items['pageInfo']['endCursor']


def _name(repo):
    return repo.rsplit('/', 1)[-1].lower() if repo else None


def window_code(repo):
    """The tmux window code of a repo's workers: mn-<PR>-..., swarm-<PR>-..., meth-<PR>-...
    (tangentswarm #220: the board's window_code; the staged repo's code for a repo on no board)."""
    return board.window_code(repo) or board.window_code(PLATFORM)


def pick(cards, live, parked, waiting, now, idle=None):
    """[(card, rule, why)] of the cards that need a worker (see the module text). Pure.
    live: {(repo name, branch)} of the live Claudes ((None, branch) when the repo is unknown);
    parked(card) and waiting(card): True when the card has a parked session or a worker on
    its way."""
    idle = IDLE_HOURS * 3600 if idle is None else idle
    out = []
    for c in cards:
        if c['col'] in HOLD_COLS or c['labels'] & HOLD_LABELS:
            continue
        if (_name(c['repo']), c['branch']) in live or (None, c['branch']) in live:
            continue
        if parked(c) or waiting(c):
            continue
        quiet = now - (c['updated'] or now)
        if quiet < idle:
            continue
        h = f"{quiet / 3600:.1f}"
        conflict = '; it conflicts with main' if c.get('mergeable') == 'CONFLICTING' else ''
        if c['draft'] and not c['reviews'] and now - (c['created'] or now) >= idle:
            out.append((c, 'draft', f"a draft with no pre-check, not marked ready, idle {h} h{conflict}"))
        elif c['col'] == board.IN_PROGRESS:
            out.append((c, 'in-progress', f"In Progress with no live worker, idle {h} h{conflict}"))
    return out


def pick_parked(cards, live, parked, waiting, now, idle=None):
    """[(card, 'parked', why)] (tangentswarm #547): the cards that pick() would give a worker
    (an idle In Progress card, or an idle draft with no pre-check), but whose worker is
    parked. A parked session is not a live worker: nobody works on the card. pick() leaves
    these cards alone, so no second worker starts next to the parked session; resume()
    resumes that session. The arguments are those of pick. Pure."""
    mine = [c for c in cards if parked(c)]
    return [(c, PARKED, f"{why}; its worker is parked and no Claude runs")
            for c, _, why in pick(mine, live, lambda c: False, waiting, now, idle)]


def order_key(pk):
    """The start order of a pick (card, rule, why) (tangentswarm #372): board.cross_board_key,
    so the methodology board first, then a fast-track PR (a label on it or on an issue it
    closes), then the rest."""
    c = pk[0]
    labels = set(c.get('labels') or ()) | set(c.get('issue_labels') or ())
    item = dict(number=int(c['n']), repo=c['repo'], labels=sorted(labels), ft=board.is_fast_track(labels))
    return board.cross_board_key(item, None), c['repo'], int(c['n'])


def p6_room(live=None, queued=None):
    """The free Project 6 worker slots now (p6cap.headroom, with the tslaunch requests in the
    spool counted). Fails closed: 0 when it cannot be read."""
    from . import p6cap, tslaunch
    try:
        q = len(tslaunch.spooled()) if queued is None else queued
        return p6cap.headroom(live=live, queued=q)[0]
    except Exception:
        return 0


def original_brief(c):
    """The path of the PR's launch brief, or None."""
    from . import brief
    if c['repo'] == PLATFORM:
        p = brief.brief_path(c['n'])
        return p if p.exists() else None
    found = sorted(Path(brief.BRIEF_DIR).glob(f"{window_code(c['repo'])}-{int(c['n'])}-*.md"))
    return found[0] if found else None


def brief_text(c, rule, why, original=None):
    b = board.for_repo(c['repo'])  # tangentswarm #220: the board's checks key
    checks = (b.checks.get(c['repo']) if b else None) or "the repo's checks, as the original brief names them"
    issue = ', '.join(f"#{i}" for i, _ in c['issues']) or 'none linked'
    first = (f"Read the original brief first: {original}. Its rules still hold."
             if original else "No launch brief was found: the PR body and the issue it closes are the spec.")
    if not c['issues'] and c.get('no_issue'):  # tangentswarm #576: a Dependabot PR needs none
        from . import noissue
        first += "\n\n" + noissue.BRIEF_RULE
    elif not c['issues']:  # tangentswarm #474: the swarm cannot merge it until it closes an issue
        first += "\n\nThis PR closes no issue in its repo. " + closing_rule()
    return f"""# {c['repo']} PR #{c['n']}: pick up idle work (tangentswarm #250)

The idle sweep started you. PR #{c['n']} ({c['url']}) on branch {c['branch']} is {why}.
No worker had it. You own it now. The issue it closes: {issue}.

{first}

1. Read the PR, its commits, reviews and comments, and the issue it closes.
2. If the branch conflicts with main, rebase it on origin/main (or merge origin/main when
   the review asked for that) and rerun the tests.
3. If the work is not done, finish it, with tests.
4. Run the checks: {checks}. They must pass. Commit and push.
5. If the work is done and the PR is a draft, mark it ready (gh pr ready {c['n']} -R {c['repo']})
   and ask for the review, as the original brief says. Then report through the swarm MCP
   (handoff), as the original brief says.

Do not ask questions in the pane. Ask only through the swarm MCP needs_input tool.
"""


def closing_rule():
    from .tslaunch import CLOSING_RULE
    return CLOSING_RULE


def write_brief(c, rule, why):
    from . import brief
    path = Path(brief.BRIEF_DIR) / f"sweep-{_name(c['repo'])}-{int(c['n'])}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(brief_text(c, rule, why, original_brief(c)))
    return path


def start(c, path, start_later=None, p6queue=None, p6queue_pr=None):
    """Queue the worker start of card c with brief path. Returns (ok, note). A Project 6 PR
    that closes no issue in its repo gets a launch keyed by the PR (tangentswarm #474)."""
    from . import tslaunch
    if c['repo'] == PLATFORM:
        from . import slots
        if not (start_later or slots.start_later)(c['n'], c['branch'], str(path)):
            return False, 'no branch: no worker start'
        return True, f"unstarted record with brief {path}: the cascade's start retry starts it"
    if board.is_flow_repo(c['repo']):  # tangentswarm #220: a board that runs the swarm flow
        if not c['issues']:
            (p6queue_pr or tslaunch.queue_pr)(c['repo'], c['n'], f"PR #{c['n']}", str(path))
            return True, f"it closes no issue in its repo: tslaunch of PR #{c['n']} queued with brief {path}"
        n, title = c['issues'][0]
        (p6queue or tslaunch.queue)(c['repo'], n, title, brief=str(path))
        return True, f"tslaunch of issue #{n} queued with brief {path}"
    return False, f"{c['repo']} has no worker start path"


def resume_text(c, why, path):
    """The one line a resumed worker gets (tangentswarm #547)."""
    return (f"Coordinator: the idle sweep resumed you. {c['repo']} PR #{c['n']} is {why}. "
            f"Read the brief {path} and follow it: finish the work, push, and report through the swarm MCP "
            "(handoff). Ask only through the swarm MCP needs_input tool.")


def resume(c, path, why, queue_revive=None, revive_p6=None, can_resume=None, starter=None):
    """Resume the parked session of card c with one line that names the brief path
    (tangentswarm #547). Returns (ok, note).
      platform   slots.queue_revive: the cascade's revive queue runs claude --resume in the
                 PR's window when a rework slot is free. The queue is the record: while it
                 holds the PR, the PR waits (slots.waiting) and the sweep leaves it alone.
                 With no worktree any more, the queue starts a worker with the brief.
      Project 6  slots.revive_p6: the parked session is resumed under the Project 6 worker
                 cap, or the line is kept for the resume. With no session that can be
                 resumed (can_resume: p6_can_resume), a worker is started with the brief
                 (starter: start). A refusal is (False, why): the sweep counts the try."""
    from . import slots
    text = resume_text(c, why, path)
    if c['repo'] == PLATFORM:
        (queue_revive or slots.queue_revive)(c['n'], text, why=f"idle sweep: {why}", branch=c['branch'],
                                             relay=str(path))
        return True, f"the resume of its parked session is queued (the cascade's revive queue); brief {path}"
    if board.is_flow_repo(c['repo']):
        if not (can_resume or p6_can_resume)(c):
            ok, note = (starter or start)(c, path)
            return ok, f"its parked session cannot be resumed (no record, worktree or transcript): {note}"
        lines = []
        rc = (revive_p6 or slots.revive_p6)(c['repo'], c['n'], text, out=lines.append,
                                            branch_of=lambda repo, n: c['branch'])
        note = '; '.join(str(x) for x in lines[-2:]) or f'rc={rc}'
        return rc == 0, note
    return False, f"{c['repo']} has no worker start path"


def p6_can_resume(c):
    """True when Project 6 card c has a parked session that slots.revive_p6 can resume: a park
    record whose worktree and transcript exist (parking.resumable), the slots.json record of a
    worker closed after its report (slots.closed_record), or, with no record at all, a worker
    window with a transcript (parking.adopt_of_pr, tangentswarm #592)."""
    from . import cloudworkers, parking, slots
    if cloudworkers.can_take(c['repo'], n=c['n']):  # tangentswarm #1030
        return True
    rec = parking.find_of_pr(repo=c['repo'], branch=c['branch'])
    if (rec and parking.resumable(rec)) or slots.closed_record(c['repo'], c['n'], c['branch']):
        return True
    # tangentswarm #592: no record, but the worktree has a transcript and its window runs a shell
    return not rec and bool(parking.adopt_safe(c['repo'], c['branch'], dry=True))


def busy_now(c, live=None, waiting=None):
    """Class 1 (tangentswarm #547): why the parked worker of pick c must not be resumed now, or
    None. Read right before the resume: a relay may have resumed it, or queued its resume,
    since the picks were made. live: live_set's value; waiting: waiting_test's test."""
    live = live_set() if live is None else live
    if (_name(c['repo']), c['branch']) in live or (None, c['branch']) in live:
        return 'a Claude runs on its branch now'
    if (waiting or waiting_test())(c):
        return 'a worker is on its way now'
    return None


def start_or_resume(c, rule, why):
    """act's default starter: resume the parked session of a 'parked' pick, else start a worker."""
    path = write_brief(c, rule, why)
    return resume(c, path, why) if rule == PARKED else start(c, path)


def park_exited(dry=False, out=print, exited=None):
    """tangentswarm #547: before the picks, record a park for each worker window whose Claude
    exited by itself (parking.exited_pass), so that the parked test sees it and its session
    can be resumed. Never stops the sweep."""
    try:
        if exited is None:
            from .parking import exited_pass as exited
        return exited(dry=dry, out=lambda line: out(f"sweep: park: {line}"))
    except Exception as e:
        out(f"sweep: the park of exited workers failed: {type(e).__name__}: {str(e)[:160]}")
        return []


# -- the live facts ---------------------------------------------------------------------------

def live_set(claudes=None):
    from . import sanity
    from . import cloudworkers  # tangentswarm #1030: a cloud run works with no Claude on this host
    cloud = {(_name(repo), branch) for repo, branch in cloudworkers.live_branches()} if claudes is None else set()
    claudes = sanity.live_claudes() if claudes is None else claudes
    return {(_name(c.get('repo')), c.get('branch')) for c in claudes if c.get('branch')} | cloud


def parked_test(st=None, windows=None, find=None):
    """parked(card): a platform parked record (slots.json), a swarm-park registry window
    of the PR (<code>-<PR>-...), or a parked session of the PR's branch in a worktree of its
    repo (parking.find_of_pr; tangentswarm #547: the fast pass records its parks only there)."""
    from . import slots
    st = slots.load() if st is None else st
    if windows is None:
        from .tick import parked_windows
        windows = parked_windows()
    if find is None:
        from .parking import find_of_pr as find
    recs = st.get('parked') or {}

    def parked(c):
        if c['repo'] == PLATFORM and (str(c['n']) in recs or
                                      any(r.get('branch') == c['branch'] for r in recs.values())):
            return True
        from . import cloudworkers
        if cloudworkers.can_take(c['repo'], n=c['n']):  # tangentswarm #1030: its thread can be resumed
            return True
        pre = f"{window_code(c['repo'])}-{int(c['n'])}-"
        if any(str(w).startswith(pre) for w in windows):
            return True
        return bool(c.get('branch') and find(repo=c['repo'], branch=c['branch']))
    return parked


def waiting_test(st=None, p6flying=None, p6kept=None, no_worker=None):
    """waiting(card): a worker on its way (slots.waiting for platform, a tslaunch in flight, or
    tangentswarm #710: a Project 6 line kept as a held wake, that parking.retry_held sends).
    tangentswarm #942: a kept line counts only while a worker can take it. With no live Claude and
    no parked session (no_worker(repo, branch): parking.no_worker, read at each call), nobody is on
    the way: the sweep starts a worker, and retry_held then sends it the kept line."""
    from . import tslaunch, parking, slots
    st = slots.load() if st is None else st
    plat = slots.waiting(st=st)
    p6flying = tslaunch.in_flight() if p6flying is None else p6flying
    if p6kept is None:
        p6kept = {(r.get('repo'), int(r['pr'])) for r in parking.pending().values()
                  if r.get('texts') and str(r.get('pr', '')).isdigit()}

    def waiting(c):
        if c['repo'] == PLATFORM:
            return int(c['n']) in plat
        if (c['repo'], int(c['n'])) in p6kept and not (no_worker or parking.no_worker)(c['repo'], c.get('branch')):
            return True
        # tangentswarm #474: a launch keyed by the PR (it closes no issue) waits as (repo, PR)
        return (c['repo'], int(c['n'])) in p6flying or any((c['repo'], int(i)) in p6flying for i, _ in c['issues'])
    return waiting


def not_in_cloud(picks, gql, out=print):
    """The picks with no cloud worker at work (cloudworkers.cloud_worker, tangentswarm #1054): a run, or a
    thread that a person started. Only the picks are looked up, so a busy card costs no read. A pick
    that cannot be read is left out: the next sweep looks again."""
    from . import cloudworkers
    left = []
    for p in picks:
        c = p[0]
        try:
            w = cloudworkers.cloud_worker(c['repo'], c['n'], gql)
        except Exception as e:
            out(f"sweep: {c['repo']}#{c['n']}: its cloud worker was not read: {type(e).__name__}: {str(e)[:160]}: no start")
            continue
        if cloudworkers.at_work(w):
            out(f"sweep: {c['repo']}#{c['n']} has a {w['provider']} cloud worker ({w['thread']}): left alone")
        else:
            left.append(p)
    return left


# -- the sweep ------------------------------------------------------------------------------

def due(d, now, every=None):
    every = EVERY if every is None else every
    return now - float(d.get('at') or 0) >= every


def held_now(c, fresh):
    """tangentswarm #404 (class 1): why pick c must not start now, from a fresh read of its PR
    and card (fresh(c): board.pr_card's dict), or None. A card moved to a hold column, a PR
    that closed or got a new head since the board read: no start. A failed read: no start
    (the next sweep tries again)."""
    try:
        now = fresh(c)
    except Exception as e:
        return f"the read before the start failed: {type(e).__name__}: {str(e)[:160]}"
    if not now or now.get('state') != 'OPEN':
        return f"the PR is {(now or {}).get('state') or 'gone'} now"
    if now.get('col') in HOLD_COLS:
        return f"its card is in {now['col']} now"
    if now.get('head') and now['head'] != c['head']:
        return f"its head is {now['head'][:8]} now"
    return None


def act(picks, d, now, dry=False, out=print, idle=None, starter=None, room=None, fresh=None, busy=None):
    """Start a worker for each pick that is due (once per head; again after idle s, up to
    MAX_TRIES), in the pick order (order_key). A platform pick starts at most MAX_STARTS per
    sweep; a Project 6 pick starts while room() (the free worker slots, read once when the
    first one is due; default p6_room) is not used up. Changes d['prs'] (the caller saves it).
    fresh(c): a fresh read of the PR and its card right before the start (held_now); a pick
    that is held now is skipped and no try is counted. busy(c) (tangentswarm #547): the same
    for a 'parked' pick whose worker runs again or is on its way (busy_now). Returns the
    started keys."""
    idle = IDLE_HOURS * 3600 if idle is None else idle
    started = []
    used = {'platform': 0, 'p6': 0}
    free = {}

    def budget(kind):
        if kind == 'platform':
            return MAX_STARTS, f"{MAX_STARTS} platform starts this sweep"
        if 'p6' not in free:
            free['p6'] = (room or p6_room)()
        return free['p6'], f"no free Project 6 worker slot ({free['p6']} free at this sweep)"
    for c, rule, why in sorted(picks, key=order_key):
        key = f"{c['repo']}#{c['n']}"
        rec = d['prs'].get(key) or {}
        if rec.get('head') != c['head']:
            rec = {'head': c['head'], 'tries': 0}
        if rec.get('at') and now - float(rec['at']) < idle:
            continue
        if int(rec.get('tries') or 0) >= MAX_TRIES:
            if not rec.get('told'):
                out(f"sweep: GAVE_UP {key} ({rule}): {why}; {MAX_TRIES} worker starts at head "
                    f"{c['head'][:8]} did not move it: a person looks")
                rec['told'] = True
                d['prs'][key] = rec
            continue
        kind = 'platform' if c['repo'] == PLATFORM else 'p6'
        cap, what = budget(kind)
        if used[kind] >= cap:
            out(f"sweep: {key} ({rule}) waits: {what}")
            if not dry:
                note_wait(d, c, now, what)
            continue
        if dry:
            out(f"sweep: would start a worker for {key} ({rule}): {why}")
            started.append(key)
            used[kind] += 1
            continue
        held = held_now(c, fresh) if fresh else None
        if not held and busy and rule == PARKED:  # tangentswarm #547: its worker may run again now
            held = busy(c)
        if held:
            out(f"sweep: {key} ({rule}) changed since the board read: {held}: no start")
            continue
        go_on = wait_goes_on(d, c, now)  # read before the start: its request has the old key
        try:
            ok, note = (starter or start_or_resume)(c, rule, why)
        except Exception as e:
            ok, note = False, f"{type(e).__name__}: {str(e)[:200]}"
        rec.update(at=now, tries=int(rec.get('tries') or 0) + 1)
        d['prs'][key] = rec
        if ok:
            started.append(key)
            used[kind] += 1
            out(f"sweep: START {key} ({rule}): {why}; {note}")
            note_wait(d, c, now, f"started: {note}", launch=launch_key(c), go_on=go_on)
        else:
            out(f"sweep: NEEDS_WORKER {key} ({rule}): {why}; not started: {note}")
            # class 3: a failed start queued nothing, so no wait is recorded for it
            (d.get('waits') or {}).pop(key, None)
    return started


# -- tangentswarm #610: the waits that the sanity check reads ---------------------------------

def wait_fresh(every=None):
    """s a slot wait counts after the sweep that saw it: two sweeps, so one late sweep does not
    end the wait."""
    return 2 * (EVERY if every is None else every)


def launch_key(c):
    """The [repo, n] key of the tslaunch request that start() queues for card c (tslaunch.in_flight
    holds it while the request waits or runs): its first closing issue, else the PR itself
    (tangentswarm #474)."""
    issues = c.get('issues') or ()
    return [c['repo'], int(issues[0][0]) if issues else int(c['n'])]


def wait_goes_on(d, c, now, flying=None):
    """True when a wait of pick c now goes on with no break from its record in d['waits'], at
    the same head: after a slot wait that the last sweeps renewed, or after a queued launch
    that is still in flight (flying(): tslaunch.in_flight, read only then). A launch that ran
    gave the PR a worker, so the next wait is a new one (Codex on PR #613). Read it before a
    start: the new request has the same key as the old one (Codex on PR #613)."""
    old = (d.get('waits') or {}).get(f"{c['repo']}#{c['n']}") or {}
    if old.get('head') != c['head']:
        return False
    if old.get('launch'):
        if flying is None:
            from . import tslaunch
            flying = tslaunch.in_flight
        return (old['launch'][0], int(old['launch'][1])) in flying()
    return now - float(old.get('at') or 0) <= wait_fresh()


def note_wait(d, c, now, why, launch=None, flying=None, go_on=None):
    """Record in d['waits'] that pick c waits for a worker (the caller saves d). since is kept
    while the wait goes on (go_on; None: wait_goes_on now), else this wait starts now."""
    waits = d.setdefault('waits', {})
    key = f"{c['repo']}#{c['n']}"
    old = waits.get(key) or {}
    if go_on is None:
        go_on = wait_goes_on(d, c, now, flying)
    rec = dict(head=c['head'], since=float(old['since']) if go_on and old.get('since') else now, at=now,
               why=str(why)[:200])
    if launch:
        rec['launch'] = list(launch)
    waits[key] = rec


def waiting_prs(now, d=None, flying=None, every=None, wait_max=None):
    """{(repo, n)} of the PRs that the sweep recorded as waiting for a worker slot, or whose
    worker start it queued, and that are not past WAIT_MAX_HOURS (tangentswarm #610). A slot wait
    counts while the last sweep saw it (wait_fresh); a queued launch while its request is in
    flight (flying: tslaunch.in_flight(), read only when a queued launch is recorded)."""
    d = load() if d is None else d
    wait_max = WAIT_MAX_HOURS * 3600 if wait_max is None else wait_max
    out = set()
    for key, rec in (d.get('waits') or {}).items():
        repo, _, n = str(key).rpartition('#')
        if not repo or not n.isdigit() or not isinstance(rec, dict):
            continue
        if now - float(rec.get('since') or rec.get('at') or 0) >= wait_max:
            continue  # it waits longer than the sweep's limit: a fault again
        launch = rec.get('launch')
        if launch:
            if flying is None:
                from . import tslaunch
                flying = tslaunch.in_flight()
            if (launch[0], int(launch[1])) not in flying:
                continue  # the launch ran or failed: the worker is there, or it is a fault
        elif now - float(rec.get('at') or 0) > wait_fresh(every):
            continue  # the sweep does not see it wait any more
        out.add((repo, int(n)))
    return out


# -- tangentswarm #266: a ready PR in a draft column -----------------------------------------

def head_reviewed(gql, c):
    """True when a Codex result names the PR's head (codexrounds.answered): the head was
    reviewed already, so a ready PR in In Progress came back for more work."""
    from . import advance, codexrounds
    return codexrounds.answered(advance.codex_details(gql, c['n'], c['repo']))


def _executor(c, dry=False):
    from . import webhook
    ex = webhook.Executor(dry=dry)
    ex.repo, ex.board_ = c['repo'], board.for_repo(c['repo']) or board.DEFAULT
    return ex


def advance_card(c, item, dry=False):
    """Move card c to Auto Review. Returns the notes. Raises when the move fails."""
    ex = _executor(c, dry)
    ex.move(c['n'], item, board.AUTO_REVIEW, repo=c['repo'])
    return ex.done


def ask_review(c, dry=False):
    """Ask Codex for card c's head (tangentswarm #84, #63: once per head). Returns the notes.
    Raises when the PR read or the ask fails."""
    ex = _executor(c, dry)
    ex.ask_codex(c['n'], c['head'], ex.pr_full(c['n']), col=board.AUTO_REVIEW)
    return ex.done


def _reread_quiet(reread, c):
    """The fresh PR card, or None when the read fails (after a failed step: its outcome)."""
    try:
        return reread(c)
    except Exception:
        return None


def fix_ready(cards, gql, dry=False, out=print, reread=None, reviewed=None, draft=None, advancer=None,
              asker=None, asks=None):
    """Fix each ready PR in a DRAFT_COLS column (see the module text). Changes the cards in
    place (draft, col), so the picks see the fixed state. Returns [(key, 'draft'|'advance')]
    of the fixes made. Each fix is told only after it worked; a failed one is tried again on
    the next sweep (nothing is recorded).

    The advance is two steps (Codex on PR #310): the move, then the Codex ask. Once the move
    worked, the card is in Auto Review, whatever the ask does, so no worker is picked for it.
    A failed ask goes in asks ({'repo#n': head}, the sweep state) and is tried again on the
    next sweep while the card is still in Auto Review at that head."""
    reread = reread or (lambda c: board.pr_card(gql, c['repo'], c['n'],
                                                next((b for b in board.BOARDS if b.number == c['board']), None)))
    reviewed = reviewed or (lambda c: head_reviewed(gql, c))
    draft = draft or (lambda c: board.make_draft(c['n'], c['repo']))
    advancer = advancer or (lambda c, item: advance_card(c, item, dry=dry))
    asker = asker or (lambda c: ask_review(c, dry=dry))
    asks = {} if asks is None else asks
    done = []

    def ask(c, key, again=False):
        try:
            notes = asker(c)
        except Exception as e:
            asks[key] = c['head']
            out(f"sweep: {key}: the Codex ask for head {c['head'][:8]} failed: {type(e).__name__}: "
                f"{str(e)[:200]}: tried again next sweep")
            return
        asks.pop(key, None)
        if again:
            out(f"sweep: ASK {key}: the Codex ask for head {c['head'][:8]} ran again ({'; '.join(notes or [])})")
        return notes

    def retry_ask(c, key):
        """A pending ask (Codex on PR #310): read the card and the PR again first. The board
        read can be stale: the card may have gone to Blocked or Needs Input, or the PR may be a
        draft now or have a new head. A failed read keeps the ask pending."""
        if c['col'] != board.AUTO_REVIEW or c['draft'] or asks[key] != c['head']:
            asks.pop(key, None)  # the card or the head moved on: the old ask is not needed
            return
        try:
            now = reread(c)
        except Exception as e:
            out(f"sweep: {key}: the read before the Codex ask failed: {type(e).__name__}: {str(e)[:200]}: "
                "tried again next sweep")
            return
        if not now or now['state'] != 'OPEN' or now['draft'] or now['col'] != board.AUTO_REVIEW \
                or now['head'] != asks[key]:
            asks.pop(key, None)
            out(f"sweep: {key}: no Codex ask: the card or PR changed since the move (now {now and now['col']}, "
                f"draft={now and now['draft']})")
            return
        ask(c, key, again=True)

    for c in cards:
        key = f"{c['repo']}#{c['n']}"
        if key in asks and not dry:
            retry_ask(c, key)
            continue
        if c['draft'] or c['col'] not in board.DRAFT_COLS:
            continue
        try:
            now = reread(c)  # class 1: the card or the PR may have changed since the board read
            if not now or now['state'] != 'OPEN' or now['draft'] or now['col'] != c['col'] or now['head'] != c['head']:
                out(f"sweep: {key} changed since the board read (now {now and now['col']}, "
                    f"draft={now and now['draft']}): no fix")
                continue
            done_work = c['col'] == board.IN_PROGRESS and not reviewed(c)
            if done_work:
                if dry:
                    out(f"sweep: would move {key} In Progress -> Auto Review: ready, and Codex has not seen "
                        f"head {c['head'][:8]}")
                    continue
                try:
                    notes = advancer(c, now['item'])
                except Exception as e:
                    # the move may have happened before the error: the card on GitHub says
                    after = _reread_quiet(reread, c)
                    if not after or after['col'] != board.AUTO_REVIEW:
                        raise
                    notes = [f"the mover raised {type(e).__name__}, but the card is in Auto Review"]
                c['col'] = board.AUTO_REVIEW  # the move worked: never a worker pick for it now
                done.append((key, 'advance'))
                out(f"sweep: ADVANCE {key} In Progress -> Auto Review: ready, and Codex has not seen head "
                    f"{c['head'][:8]} ({'; '.join(notes or [])})")
                ask(c, key)
                continue
            if dry:
                out(f"sweep: would convert {key} to a draft: ready in {c['col']}")
                continue
            if not draft(c):
                after = _reread_quiet(reread, c)  # gh may have converted it and a later step failed
                if not after or not after['draft']:
                    out(f"sweep: {key}: the draft conversion failed (see the event log): tried again next sweep")
                    continue
                c['draft'] = True
                done.append((key, 'draft'))
                out(f"sweep: DRAFT {key}: was ready in {c['col']}; it is a draft now, but a later step "
                    "(the merge-ready label removal) failed: see the event log")
                continue
            c['draft'] = True
            done.append((key, 'draft'))
            out(f"sweep: DRAFT {key}: was ready in {c['col']}")
        except Exception as e:
            out(f"sweep: {key}: the not-draft fix failed: {type(e).__name__}: {str(e)[:200]}")
    return done


# -- tangentswarm #761: a draft that a dead local test runner sent back before #752 ----------

GONE_COLS = (board.IN_PROGRESS, board.NEEDS_INPUT)  # where such a draft waits: its worker, or a question


def gone_record(c, state_dir=None):
    """The local test record of card c's head when it is a failure that only says the runner
    died, was interrupted or did not start (localtests.runner_gone; written as 'fail' before
    #752), else None. A record of a real test failure or a timeout is never such a record."""
    from . import localtests
    if not c.get('head'):
        return None
    st = localtests.read_state(c['repo'], c['head'], state_dir)
    return st if st and st.get('status') == 'fail' and localtests.runner_gone(st) else None


def gone_bounce(c, log=None):
    """True when the last logged move of card c into In Progress at its head is a Merging
    send-back for a dead runner ("local tests on <head> failed: local test runner ... exited
    unexpectedly"). A later bounce on the same head for another reason (a conflict, a Codex
    thread, a closing link) is the worker's work: False."""
    from . import localtests, moves
    note = moves.last_into(c['n'], board.IN_PROGRESS, c['head'], log=log)
    if not note:
        return False
    tag = f"local tests on {c['head'][:8]} failed: "
    _, hit, why = note.partition(tag)
    return bool(hit) and bool(localtests.RUNNER_GONE_RE.match(why))


def requeue_card(c, item, frm, dry=False):
    """Move card c from frm to Auto Review (frm: a rate-limit retry moves only a card still in
    frm). Returns the notes. Raises when the move fails."""
    from . import moves
    ex = _executor(c, dry)
    if ex.move(c['n'], item, board.AUTO_REVIEW, repo=c['repo'], frm=frm) is False:  # an archived card
        raise RuntimeError(f"not moved: {'; '.join(ex.done[-1:])}")
    if not dry:
        moves.log_move(c['n'], frm, board.AUTO_REVIEW, c['head'],
                       note='idle sweep: a dead local test runner sent it back; tests run again (tangentswarm #761)')
    return ex.done


def requeue_gone(cards, gql, d, dry=False, out=print, live=None, reread=None, record=None, bounce=None,
                 ready=None, mover=None, draft=None, asker=None):
    """tangentswarm #761: before #752, a dead local test runner on a PR's head was a test
    failure, and the Merging place sent the PR back to In Progress as a draft. #752 holds such
    a PR in Merging, but the PRs it sent back before stay drafts: the idle sweep revives their
    worker, and the worker asks Michal. This pass sends them back to the tests instead.

    A card qualifies when it is an open draft in In Progress or Needs Input, no Claude runs on
    its branch, the local test record of its head is a dead-runner failure (gone_record), and
    its last move into In Progress at that head was the Merging send-back for it (gone_bounce).
    Then, after a fresh read of the card and the record (class 1): the PR is marked ready,
    the card moves to Auto Review, and Codex is asked for the head (as fix_ready's advance; a
    head Codex already answered gets its MinBot check, #625), so the Merging place runs the
    tests again under #752. Its worker is not revived. Each step is told after it worked
    (class 3): a failed mark changes nothing; a failed move makes the PR a draft again
    (class 6); a failed Codex ask goes in d['asks'], which fix_ready tries again. Once per
    head (d['gone'], keyed by repo#n: class 4); a later bounce on the head is the worker's.
    Changes the cards in place, so the picks skip them. Returns the keys requeued."""
    reread = reread or (lambda c: board.pr_card(gql, c['repo'], c['n'],
                                                next((b for b in board.BOARDS if b.number == c['board']), None)))
    record = record or gone_record
    bounce = bounce or gone_bounce
    ready = ready or (lambda c: _mark_ready(c))
    mover = mover or (lambda c, item, frm: requeue_card(c, item, frm, dry=dry))
    draft = draft or (lambda c: board.make_draft(c['n'], c['repo']))
    asker = asker or (lambda c: ask_review(c, dry=dry))

    def reready(c):
        """tangentswarm #878: swarm-webhook makes a PR that is ready in Needs Input a draft again. It
        may have done so between the ready mark and the move: then mark it ready once more. A
        failed read or ready mark is kept in draftq (Codex on PR #879): no later sweep fixes a
        draft in Auto Review, but swarm-promoted tries it again."""
        from . import draftq
        draftq.undo_if_moved(c['repo'], c['n'], lambda repo, n: reread(c), lambda repo, n: ready(c), out)
    done_heads = d.setdefault('gone', {})
    asks = d.setdefault('asks', {})
    done = []
    for c in cards:
        key = f"{c['repo']}#{c['n']}"
        if not c['draft'] or c['col'] not in GONE_COLS or c['labels'] & HOLD_LABELS:
            continue
        if (done_heads.get(key) or {}).get('head') == c['head']:
            continue  # requeued once at this head: a new bounce on it is the worker's
        try:
            if record(c) is None or not bounce(c):
                continue
        except Exception as e:
            out(f"sweep: {key}: the dead-runner check failed: {type(e).__name__}: {str(e)[:160]}")
            continue
        live_now = live_set() if live is None else live
        if (_name(c['repo']), c['branch']) in live_now or (None, c['branch']) in live_now:
            out(f"sweep: {key}: a dead local test runner sent it back, but a Claude runs on its branch: left to it")
            continue
        why = f"a dead local test runner sent head {c['head'][:8]} back from Merging (tangentswarm #761)"
        if dry:
            out(f"sweep: would mark {key} ready and move it {c['col']} -> Auto Review: {why}")
            continue
        try:
            now = reread(c)  # class 1: the card, the PR and the record right before the action
            if not now or now['state'] != 'OPEN' or not now['draft'] or now['col'] != c['col'] \
                    or now['head'] != c['head']:
                out(f"sweep: {key} changed since the board read (now {now and now['col']}, "
                    f"draft={now and now['draft']}): no requeue")
                continue
            if record(c) is None:
                out(f"sweep: {key}: the local test record of {c['head'][:8]} changed: no requeue")
                continue
        except Exception as e:
            out(f"sweep: {key}: the read before the requeue failed: {type(e).__name__}: {str(e)[:160]}: "
                "tried again next sweep")
            continue
        try:
            ready(c)
        except Exception as e:
            out(f"sweep: {key}: gh pr ready failed: {type(e).__name__}: {str(e)[:160]}: tried again next sweep")
            continue
        try:
            notes = mover(c, now['item'], c['col'])
        except Exception as e:
            after = _reread_quiet(reread, c)  # the move may have happened before the error
            fail = f"the move to Auto Review failed: {type(e).__name__}: {str(e)[:160]}"
            same = bool(after) and after.get('state') == 'OPEN' and after.get('head') == c['head']
            if same and after.get('col') == board.AUTO_REVIEW:
                notes = [f"the mover raised {type(e).__name__}, but the card is in Auto Review"]
            elif same and after.get('col') == c['col']:
                # class 6: the card did not move, so the ready mark is rolled back
                undone = 'it is a draft again' if draft(c) else 'the draft conversion failed too (see the event log)'
                out(f"sweep: {key}: {fail}: {undone}; tried again next sweep")
                continue
            else:
                # Codex on PR #765: another handler moved the card, a new head came or the read
                # failed. A rollback would undo newer work: leave the PR as it is, record nothing.
                state = (f"now {after.get('col')} at {(after.get('head') or '')[:8]}, {after.get('state')}"
                         if after else 'the read after it failed')
                out(f"sweep: {key}: {fail}; the card or PR changed ({state}): no rollback, no requeue")
                if not after or after.get('col') == board.AUTO_REVIEW:
                    reready(c)  # the move may have reached GitHub
                continue
        reready(c)
        frm = c['col']
        c['col'], c['draft'] = board.AUTO_REVIEW, False  # never a worker pick for it now
        done_heads[key] = {'head': c['head'], 'at': time.time()}
        done.append(key)
        out(f"sweep: REQUEUE {key} {frm} -> Auto Review, marked ready: {why}; the Merging place runs the "
            f"tests again ({'; '.join(notes or [])})")
        try:
            asker(c)
            asks.pop(key, None)
        except Exception as e:
            asks[key] = c['head']
            out(f"sweep: {key}: the Codex ask for head {c['head'][:8]} failed: {type(e).__name__}: "
                f"{str(e)[:200]}: tried again next sweep")
    return done


# -- tangentswarm #798: the old Needs Input question of a requeued PR -------------------------

SETTLE_MARK = '<!-- swarm-requeue-settled -->'  # webhook.ours: a swarm post, never an answer

SETTLE_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
 pullRequest(number:$n){state isDraft headRefOid
  closingIssuesReferences(first:5){nodes{number repository{nameWithOwner}
   comments(last:1){nodes{body createdAt}}}}}}}"""


def settle_text(key, head):
    return (f"{SETTLE_MARK}\nThe swarm moved {key} back to Auto Review at head {head[:8]}: a dead local "
            "test runner sent it back from Merging, not a worker question (tangentswarm #761). The "
            "Needs Input question above is moot, so it no longer holds the PR (tangentswarm #798). "
            "A new question after this comment holds it again.")


def read_settle(gql, c):
    """The SETTLE_Q read of card c's PR: {'state', 'isDraft', 'headRefOid', 'closingIssuesReferences'}."""
    owner, name = c['repo'].split('/')
    d = gql(SETTLE_Q, owner=owner, name=name, n=int(c['n']))
    return ((d or {}).get('repository') or {}).get('pullRequest') or {}


def _post_comment(repo, n, body):
    from . import ghretry, proc
    ghretry.comment(lambda argv: proc.sh(*argv, who='swarm-sweep'), repo, n, body, backoff=())


def _settle_plan(pr, c, key, rec, out, say=True):
    """The issue keys (repo#n) of PR pr (a SETTLE_Q read) whose last comment is a Needs Input
    question from before the requeue of record rec, or None when the PR is not open at the
    requeued head as a ready PR any more. say: tell each issue left with a newer question."""
    from .stophook import QUESTION_MARK
    if pr.get('state') != 'OPEN' or pr.get('isDraft') or pr.get('headRefOid') != rec.get('head'):
        out(f"sweep: {key} changed since the requeue (state {pr.get('state')}, draft={pr.get('isDraft')}, "
            f"head {(pr.get('headRefOid') or '-')[:8]}): no question settle")
        return None
    at, todo = rec.get('at'), []
    for i in (pr.get('closingIssuesReferences') or {}).get('nodes') or []:
        last = ((i.get('comments') or {}).get('nodes') or [{}])[-1]
        if QUESTION_MARK not in (last.get('body') or ''):
            continue
        asked = _ts(last.get('createdAt'))
        ikey = f"{(i.get('repository') or {}).get('nameWithOwner') or c['repo']}#{i.get('number')}"
        if asked is None or at is None or asked >= at:
            if say:
                out(f"sweep: {key}: issue {ikey} has a question from after the requeue: left to hold the PR")
            continue
        todo.append(ikey)
    return todo


def settle_gone(cards, gql, d, dry=False, out=print, read=None, post=None):
    """tangentswarm #798: a PR that requeue_gone moved out of Needs Input still had the worker's
    old Needs Input question (stophook.QUESTION_MARK) as the last comment of the issue it
    closes, and advance.open_question held it in Auto Review on that question. For each
    requeue record in d['gone'] that is not settled yet (a record from before #798 has no
    'settled' key, so it gets this pass too: class 3 of the checklist, legacy state), this pass posts SETTLE_MARK on each closing issue whose last
    comment is such a question from before the requeue ('at'). Then that question is not the
    last comment, so open_question passes; a new question after the marker holds the PR again.

    The card must still be open on a board at the requeued head, not a draft, and out of
    In Progress and Needs Input (a card back there may have a live question). A fresh read of
    the PR and its issues comes right before each post (class 1; Codex on PR #804); a question
    newer than the requeue is never settled. The record is marked settled only after every post worked
    (class 3); a failed read or post leaves it for the next sweep. A second run reads the
    marker as the last comment and posts nothing (class 4). Returns the issue keys settled."""
    read = read or (lambda c: read_settle(gql, c))
    post = post or _post_comment
    by_key = {f"{c['repo']}#{c['n']}": c for c in cards}
    done = []
    for key, rec in list((d.get('gone') or {}).items()):
        if not isinstance(rec, dict) or rec.get('settled'):
            continue
        c = by_key.get(key)
        if not c or c['head'] != rec.get('head') or c['draft'] or c['col'] in GONE_COLS:
            continue
        try:
            todo = _settle_plan(read(c), c, key, rec, out)
        except Exception as e:
            out(f"sweep: {key}: the read before the question settle failed: {type(e).__name__}: "
                f"{str(e)[:160]}: tried again next sweep")
            continue
        if todo is None:
            continue
        if dry:
            for ikey in todo:
                out(f"sweep: would settle the old Needs Input question on {ikey} for {key}")
            continue
        ok = True
        for ikey in todo:
            # Codex on PR #804: a new question can come on an issue while the swarm posts on
            # another one. Read the PR and its issues again right before each post (class 1).
            try:
                now = _settle_plan(read(c), c, key, rec, out, say=False)
            except Exception as e:
                ok = False
                out(f"sweep: {key}: the read before the settle comment on {ikey} failed: "
                    f"{type(e).__name__}: {str(e)[:160]}: tried again next sweep")
                break
            if now is None:
                ok = False
                break
            if ikey not in now:
                out(f"sweep: {key}: issue {ikey} changed before the settle comment: no post")
                continue
            irepo, n = ikey.rsplit('#', 1)
            try:
                post(irepo, int(n), settle_text(key, rec['head']))
            except Exception as e:
                ok = False
                out(f"sweep: {key}: the settle comment on {ikey} failed: {type(e).__name__}: "
                    f"{str(e)[:160]}: tried again next sweep")
                continue
            done.append(ikey)
            out(f"sweep: SETTLE {ikey}: its old Needs Input question no longer holds {key} (tangentswarm #798)")
        if ok:
            rec['settled'] = True
    return done


def _mark_ready(c):
    from . import draftq
    draftq.mark_ready(c['repo'], c['n'])


def prune(d, cards, read_repos):
    """Forget the records of PRs that are not open on a board any more. Only a record of a
    repo whose board was read is forgotten (Codex on PR #274): a board that was not read
    keeps its records, so a failed read never resets the MAX_TRIES count."""
    keep = {f"{c['repo']}#{c['n']}" for c in cards}
    for k in [k for k in d['prs'] if k not in keep and k.rsplit('#', 1)[0] in read_repos]:
        d['prs'].pop(k)
    asks = d.get('asks') or {}
    for k in [k for k in asks if k not in keep and k.rsplit('#', 1)[0] in read_repos]:
        asks.pop(k)
    waits = d.get('waits') or {}  # tangentswarm #610
    for k in [k for k in waits if k not in keep and k.rsplit('#', 1)[0] in read_repos]:
        waits.pop(k)
    gone = d.get('gone') or {}  # tangentswarm #761
    for k in [k for k in gone if k not in keep and k.rsplit('#', 1)[0] in read_repos]:
        gone.pop(k)


def run(gql, now=None, dry=False, out=print, boards=None, live=None, parked=None, waiting=None,
        starter=None, force=False, fix=None, room=None, fresh=None, exited=None, busy=None, gone=None, settle=None):
    """One sweep of every board (at most once every EVERY s unless force). Returns the started
    keys, or None when it was not due. A board whose read fails is skipped with one line.
    fix: keyword arguments of fix_ready (the tests' fakes). fresh: act's read right before a
    start (default: board.pr_card on the card's board). exited: parking.exited_pass (the
    tests' fake), or False for no park of exited workers. busy: act's check of a 'parked' pick
    right before its resume (default: busy_now). gone: keyword arguments of requeue_gone (the
    tests' fakes); settle: those of settle_gone (tangentswarm #798)."""
    now = time.time() if now is None else now
    d = load()
    if not force and not due(d, now):
        return None
    cards, read_repos = [], set()
    for b in board.BOARDS if boards is None else boards:
        if b.manager:  # tangentswarm #220: a manager bot runs its own workers; none are swarm workers
            continue
        try:
            cards += read_cards(gql, b)
            read_repos |= set(b.repos)
        except Exception as e:
            out(f"sweep: board {b.number} not read: {type(e).__name__}: {str(e)[:160]}")
    fix_ready(cards, gql, dry=dry, out=out, asks=d.setdefault('asks', {}), **(fix or {}))
    try:  # tangentswarm #761: never stops the sweep
        requeue_gone(cards, gql, d, dry=dry, out=out, live=live, **(gone or {}))
    except Exception as e:
        out(f"sweep: the dead-runner requeue failed: {type(e).__name__}: {str(e)[:160]}")
    try:  # tangentswarm #798: never stops the sweep
        settle_gone(cards, gql, d, dry=dry, out=out, **(settle or {}))
    except Exception as e:
        out(f"sweep: the question settle failed: {type(e).__name__}: {str(e)[:160]}")
    picks = []
    if cards:
        if exited is not False:  # tangentswarm #547: first, so that the parked test sees the new records
            park_exited(dry=dry, out=out, exited=exited)
        live = live_set() if live is None else live
        parked, waiting = parked or parked_test(), waiting or waiting_test()
        picks = pick(cards, live, parked, waiting, now) + pick_parked(cards, live, parked, waiting, now)
        picks = not_in_cloud(picks, gql, out)
    if fresh is None:
        def fresh(c):
            return board.pr_card(gql, c['repo'], c['n'], next((b for b in board.BOARDS if b.number == c['board']), None))
    started = act(picks, d, now, dry=dry, out=out, starter=starter, room=room, fresh=fresh,
                  busy=busy_now if busy is None else busy)
    if not dry:
        prune(d, cards, read_repos)
        d['at'] = now
        save(d)
    if not picks:
        out(f"sweep: {len(cards)} open board PRs; none idle with no worker")
    return started


def main(argv=None):
    """swarm-sweep [--apply]: run the idle sweep now (dry by default)."""
    import argparse
    ap = argparse.ArgumentParser(prog='swarm-sweep', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--apply', action='store_true', help='start the workers (default: print only)')
    a = ap.parse_args(argv)
    from .advance import hr_gate
    run(hr_gate()['gql'], dry=not a.apply, force=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
