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
    slots.waiting; a queued or running Project 6 launch, p6launch.in_flight)
  - nothing happened on the PR for IDLE_HOURS (its updatedAt)
  - the card is not in Needs Input, Parked, Done or Canceled, and has no blocked or
    parked label (an intentional hold, tangentswarm #245)

Each pick gets a worker with a sweep brief (BRIEF_DIR/sweep-<repo name>-<PR>.md): finish
the work, or pre-check and mark the PR ready if the work is already done. The worker start
goes through the paths the swarm already has, so the capacity and memory limits hold:
  platform     slots.start_later: an unstarted record; the cascade's start retry starts it
  Project 6    p6launch.queue with the brief: the swarm-promoted daemon starts it

A pick is acted on once per head. When the same head is still idle and workerless
IDLE_HOURS later, it is tried again, up to MAX_TRIES times; then one GAVE_UP line names it,
so a person looks. At most MAX_STARTS starts per sweep. The sweep runs from the cascade
(Cascade.sweep), at most once every EVERY seconds.

Before the picks, the sweep fixes each ready (not draft) PR in In Progress, Needs Input or
Parked (board.DRAFT_COLS; tangentswarm #266, the sanity rule not-draft). It reads the PR and
its card again first and skips the PR when either changed. Then:
  advance  In Progress, and no Codex result names the head: the worker marked a new head
           ready, so the work is done. The card goes to Auto Review, and "@codex review" is
           asked for the head (the same as a push to a ready PR in In Progress, #84).
  draft    every other one (a head that Codex has seen came back, a question in Needs Input,
           a Parked PR): the PR becomes a draft. An In Progress draft with no worker is then
           picked as usual and gets one.

State: <alerts state dir>/sweep.json {'at': last sweep, 'prs': {'repo#n': {head, at, tries}}}
"""
import json
import os
import time
from datetime import datetime
from pathlib import Path

from . import board

IDLE_HOURS = float(os.environ.get('SWARM_SWEEP_IDLE_HOURS', '2'))
EVERY = int(os.environ.get('SWARM_SWEEP_EVERY', '1800'))  # s between sweeps
MAX_STARTS = int(os.environ.get('SWARM_SWEEP_MAX_STARTS', '2'))  # worker starts per sweep
MAX_TRIES = int(os.environ.get('SWARM_SWEEP_MAX_TRIES', '3'))  # starts per PR head
HOLD_COLS = (board.NEEDS_INPUT, board.PARKED, board.DONE, board.CANCELED)
HOLD_LABELS = {'blocked', 'parked'}
PLATFORM = 'tangentcode/platform'

ITEMS_Q = """query($org:String!,$n:Int!,$c:String){organization(login:$org){projectV2(number:$n){
 items(first:100, after:$c){pageInfo{hasNextPage endCursor} nodes{id
  fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}
  content{__typename ...on PullRequest{number state isDraft createdAt updatedAt headRefName headRefOid
   mergeable url repository{nameWithOwner} labels(first:15){nodes{name}} reviews(first:1){totalCount}
   closingIssuesReferences(first:5){nodes{number title repository{nameWithOwner}}}}}}}}}}"""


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
    created, updated, reviews, mergeable, labels, issues: [(number, title)]}]."""
    out, cursor = [], None
    while True:
        items = gql(ITEMS_Q, org=org or b.owner, n=b.number, c=cursor)['organization']['projectV2']['items']  # #220
        for it in items['nodes']:
            c = it.get('content') or {}
            repo = (c.get('repository') or {}).get('nameWithOwner')
            if c.get('__typename') != 'PullRequest' or c.get('state') != 'OPEN' or repo not in b.repos:
                continue
            issues = [(i['number'], i.get('title') or '') for i in (c.get('closingIssuesReferences') or {})
                      .get('nodes') or [] if (i.get('repository') or {}).get('nameWithOwner') == repo]
            out.append(dict(board=b.number, repo=repo, n=c['number'], col=board.column(it.get('fieldValueByName')),
                            draft=bool(c.get('isDraft')), branch=c.get('headRefName'), head=c.get('headRefOid') or '',
                            url=c.get('url') or f"https://github.com/{repo}/pull/{c['number']}",
                            created=_ts(c.get('createdAt')), updated=_ts(c.get('updatedAt')),
                            reviews=int((c.get('reviews') or {}).get('totalCount') or 0),
                            mergeable=c.get('mergeable'),
                            labels={l['name'].lower() for l in (c.get('labels') or {}).get('nodes') or []},
                            issues=issues))
        if not items['pageInfo']['hasNextPage']:
            return out
        cursor = items['pageInfo']['endCursor']


def _name(repo):
    return repo.rsplit('/', 1)[-1].lower() if repo else None


def window_code(repo):
    """The tmux window code of a repo's workers: mn-<PR>-..., swarm-<PR>-..., meth-<PR>-...
    (tangentswarm #220: the board's window_code; 'mn' for a repo on no board)."""
    return board.window_code(repo) or 'mn'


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
            out.append((c, 'in-progress', f"In Progress with no live or parked worker, idle {h} h{conflict}"))
    return out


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


def write_brief(c, rule, why):
    from . import brief
    path = Path(brief.BRIEF_DIR) / f"sweep-{_name(c['repo'])}-{int(c['n'])}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(brief_text(c, rule, why, original_brief(c)))
    return path


def start(c, path, start_later=None, p6queue=None):
    """Queue the worker start of card c with brief path. Returns (ok, note)."""
    from . import p6launch
    if c['repo'] == PLATFORM:
        from . import slots
        if not (start_later or slots.start_later)(c['n'], c['branch'], str(path)):
            return False, 'no branch: no worker start'
        return True, f"unstarted record with brief {path}: the cascade's start retry starts it"
    if board.is_flow_repo(c['repo']):  # tangentswarm #220: a board that runs the swarm flow
        if not c['issues']:
            return False, 'it closes no issue in its repo, so p6launch cannot start it: start it by hand'
        n, title = c['issues'][0]
        (p6queue or p6launch.queue)(c['repo'], n, title, brief=str(path))
        return True, f"p6launch of issue #{n} queued with brief {path}"
    return False, f"{c['repo']} has no worker start path"


# -- the live facts ---------------------------------------------------------------------------

def live_set(claudes=None):
    from . import sanity
    claudes = sanity.live_claudes() if claudes is None else claudes
    return {(_name(c.get('repo')), c.get('branch')) for c in claudes if c.get('branch')}


def parked_test(st=None, windows=None):
    """parked(card): a platform parked record (slots.json), or a swarm-park registry window
    of the PR (<code>-<PR>-...)."""
    from . import slots
    st = slots.load() if st is None else st
    if windows is None:
        from .tick import parked_windows
        windows = parked_windows()
    recs = st.get('parked') or {}

    def parked(c):
        if c['repo'] == PLATFORM and (str(c['n']) in recs or
                                      any(r.get('branch') == c['branch'] for r in recs.values())):
            return True
        pre = f"{window_code(c['repo'])}-{int(c['n'])}-"
        return any(str(w).startswith(pre) for w in windows)
    return parked


def waiting_test(st=None, p6flying=None):
    """waiting(card): a worker on its way (slots.waiting for platform, a p6launch in flight)."""
    from . import p6launch, slots
    st = slots.load() if st is None else st
    plat = slots.waiting(st=st)
    p6flying = p6launch.in_flight() if p6flying is None else p6flying

    def waiting(c):
        if c['repo'] == PLATFORM:
            return int(c['n']) in plat
        return any((c['repo'], int(i)) in p6flying for i, _ in c['issues'])
    return waiting


# -- the sweep ------------------------------------------------------------------------------

def due(d, now, every=None):
    every = EVERY if every is None else every
    return now - float(d.get('at') or 0) >= every


def act(picks, d, now, dry=False, out=print, idle=None, starter=None):
    """Start a worker for each pick that is due (once per head; again after idle s, up to
    MAX_TRIES). Changes d['prs'] (the caller saves it). Returns the started keys."""
    idle = IDLE_HOURS * 3600 if idle is None else idle
    started = []
    for c, rule, why in picks:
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
        if len(started) >= MAX_STARTS:
            out(f"sweep: {key} ({rule}) waits: {MAX_STARTS} starts this sweep")
            continue
        if dry:
            out(f"sweep: would start a worker for {key} ({rule}): {why}")
            started.append(key)
            continue
        try:
            ok, note = (starter or (lambda c, rule, why: start(c, write_brief(c, rule, why))))(c, rule, why)
        except Exception as e:
            ok, note = False, f"{type(e).__name__}: {str(e)[:200]}"
        rec.update(at=now, tries=int(rec.get('tries') or 0) + 1)
        d['prs'][key] = rec
        if ok:
            started.append(key)
            out(f"sweep: START {key} ({rule}): {why}; {note}")
        else:
            out(f"sweep: NEEDS_WORKER {key} ({rule}): {why}; not started: {note}")
    return started


# -- tangentswarm #266: a ready PR in a draft column -----------------------------------------

def head_reviewed(gql, c):
    """True when a Codex result names the PR's head (codexrounds.answered): the head was
    reviewed already, so a ready PR in In Progress came back for more work."""
    from . import advance, codexrounds
    return codexrounds.answered(advance.codex_details(gql, c['n'], c['repo']))


def advance_card(c, item, dry=False):
    """Move card c to Auto Review and ask Codex for its head (tangentswarm #84, #63: once per
    head). Returns the notes. Raises when the move fails."""
    from . import webhook
    ex = webhook.Executor(dry=dry)
    ex.repo, ex.board_ = c['repo'], board.for_repo(c['repo']) or board.DEFAULT
    ex.move(c['n'], item, board.AUTO_REVIEW, repo=c['repo'])
    full = ex.pr_full(c['n'])
    ex.ask_codex(c['n'], c['head'], full, col=board.AUTO_REVIEW)
    return ex.done


def fix_ready(cards, gql, dry=False, out=print, reread=None, reviewed=None, draft=None, advancer=None):
    """Fix each ready PR in a DRAFT_COLS column (see the module text). Changes the cards in
    place (draft, col), so the picks see the fixed state. Returns [(key, 'draft'|'advance')]
    of the fixes made. Each fix is told only after it worked; a failed one is tried again on
    the next sweep (nothing is recorded)."""
    reread = reread or (lambda c: board.pr_card(gql, c['repo'], c['n'],
                                                next((b for b in board.BOARDS if b.number == c['board']), None)))
    reviewed = reviewed or (lambda c: head_reviewed(gql, c))
    draft = draft or (lambda c: board.make_draft(c['n'], c['repo']))
    advancer = advancer or (lambda c, item: advance_card(c, item, dry=dry))
    done = []
    for c in cards:
        if c['draft'] or c['col'] not in board.DRAFT_COLS:
            continue
        key = f"{c['repo']}#{c['n']}"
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
                notes = advancer(c, now['item'])
                c['col'] = board.AUTO_REVIEW
                done.append((key, 'advance'))
                out(f"sweep: ADVANCE {key} In Progress -> Auto Review: ready, and Codex has not seen head "
                    f"{c['head'][:8]} ({'; '.join(notes or [])})")
                continue
            if dry:
                out(f"sweep: would convert {key} to a draft: ready in {c['col']}")
                continue
            if not draft(c):
                out(f"sweep: {key}: the draft conversion failed (see the event log): tried again next sweep")
                continue
            c['draft'] = True
            done.append((key, 'draft'))
            out(f"sweep: DRAFT {key}: was ready in {c['col']}")
        except Exception as e:
            out(f"sweep: {key}: the not-draft fix failed: {type(e).__name__}: {str(e)[:200]}")
    return done


def prune(d, cards, read_repos):
    """Forget the records of PRs that are not open on a board any more. Only a record of a
    repo whose board was read is forgotten (Codex on PR #274): a board that was not read
    keeps its records, so a failed read never resets the MAX_TRIES count."""
    keep = {f"{c['repo']}#{c['n']}" for c in cards}
    for k in [k for k in d['prs'] if k not in keep and k.rsplit('#', 1)[0] in read_repos]:
        d['prs'].pop(k)


def run(gql, now=None, dry=False, out=print, boards=None, live=None, parked=None, waiting=None,
        starter=None, force=False, fix=None):
    """One sweep of every board (at most once every EVERY s unless force). Returns the started
    keys, or None when it was not due. A board whose read fails is skipped with one line.
    fix: keyword arguments of fix_ready (the tests' fakes)."""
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
    fix_ready(cards, gql, dry=dry, out=out, **(fix or {}))
    picks = pick(cards, live_set() if live is None else live, parked or parked_test(),
                 waiting or waiting_test(), now) if cards else []
    started = act(picks, d, now, dry=dry, out=out, starter=starter)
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
