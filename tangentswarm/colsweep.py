"""swarm-colsweep: move cards that sit in a column they do not belong in (tangentswarm #265). No AI.

Parking is no longer part of the flow, but issue cards still sat in Parked (platform #161,
#163; the column is Blocked now, tangentswarm #432). Open issues sat in Done (platform #353), and a pull request sat in Discuss, an issue
column (platform PR #704). This sweep reads every swarm board (board.BOARDS; never a board
with flow = "manager": its manager bot runs its own flow, tangentswarm #220) and puts each
such card in a valid column. The column groups are the ones of tangentswarm.sanity:

  issue columns   Inbox, Triage, Discuss, Backlog, Active
  PR columns      In Progress, Auto Review, Ready, Merging, Human Review
  both            Needs Input (tangentswarm.questioncard), Done, Canceled, Blocked (an item
                  with the `blocked` label; tangentswarm #432)

The rules (target):

  open-issue-no-status an open issue with an empty Status -> Triage, the column a new issue gets
                       (tangentswarm #1018: its opened delivery was lost). A card added less than
                       webhook.NEW_ISSUE_GRACE s ago waits for the next pass: its filer sets the
                       Status in a second call (#502). A PR or a closed issue with an empty
                       Status is left to the sanity check
  open-issue-parked    an open issue in Blocked without the `blocked` label -> Triage (it was
                       put on hold: Michal decides again). An open issue in Blocked with the
                       label waits there for its blockers (#432). An open issue in Canceled
                       stays: Canceled is a deliberate end state, open or closed (#753)
  open-issue-pr-col    an open issue in another PR column -> Active when an open PR closes
                       it, else Backlog
  open-issue-done      an open issue in Done: a PR merged into the repo's base branch closes it
                       -> the issue is closed as completed (the card stays in Done); a PR
                       merged only into another branch -> left alone, a person looks; no
                       merged PR -> Active when an open PR closes it, else Backlog
  closed-issue         a closed issue in any column but Done follows tangentswarm #122:
                       Done when closed as completed, Canceled when not planned or a
                       duplicate. A closed issue in Done is fine. A closed issue in Canceled
                       as not planned is fine.
  pr-issue-col         a pull request in an issue column -> its PR column: open draft -> In
                       Progress, open and ready -> Auto Review, merged into the base branch
                       -> Done, merged into another branch -> In Progress, closed -> Canceled

Done labels (tangentswarm #787): a card in Done whose item is done (a merged PR, or an issue
closed as completed) loses its fast-track, blocked and slow-track labels (donelabels.drop
reads the item again first). The webhook removes them at the merge, the close and the move
into Done; this pass catches an event that was lost.

A rule that needs an issue's closing PRs leaves the card alone when the list of those PRs
has more pages than one read shows. An open issue with a launch in flight (a platform launch record, a queued or running
tslaunch) is left alone this pass. A board with no option id for the target column is left
alone, with one line.

No state file: each pass reads the board again, so a failed move or close is tried again on
the next pass, and a later pass finds nothing to move. Before each action the card is read
again (one node query), the rule is applied to the fresh card, and the action runs only when
the column and the target are still the same. One lock (colsweep.lock beside the alerts
state) keeps the watchdog thread and swarm-colsweep --apply from running a pass at the same
time.

The watchdog thread of swarm-promoted runs it every watchdog.SWEEP_EVERY s. After each board
sync, swarm-promoted also runs the open-issue-no-status rule on the Project 4 cards that the
sync found with an empty Status (repair_empty, promoted.empty_status; tangentswarm #1018).

    swarm-colsweep            dry run: print the moves
    swarm-colsweep --apply    move the cards and close the issues
"""
import argparse
import contextlib
import fcntl
import sys
import time
from datetime import datetime
from pathlib import Path

from . import board, tracking

ISSUE_COLS = (board.INBOX, board.TRIAGE, board.DISCUSS, board.BACKLOG, board.ACTIVE)
PR_FLOW_COLS = (board.IN_PROGRESS, board.AUTO_REVIEW, board.PRE_MERGE, board.MERGE_QUEUE, board.READY, board.STAGING,
                board.HUMAN_REVIEW)
HOLD_ISSUE_COLS = (board.BLOCKED,)  # an open issue here was put on hold: Triage
# tangentswarm #832: the columns where an open issue does not stay (decide): the pull-request
# columns, Done, Blocked (its label puts it there, not a hand move), and Needs Input.
NO_TICKET_COLS = PR_FLOW_COLS + (board.DONE,) + HOLD_ISSUE_COLS + (board.NEEDS_INPUT,)
BLOCKED_LABEL = 'blocked'  # tangentswarm #432: an open issue in Blocked with this label is held there
PLATFORM = board.PLATFORM_REPO
NO_STATUS = 'open-issue-no-status'  # tangentswarm #1018
CLOSED_ISSUE = 'closed-issue'
# tangentswarm #1017: the rules that only keep the board in step with GitHub. They are the only ones
# for a card of a tracking-only board that is not opted in.
SYNC_RULES = (NO_STATUS, CLOSED_ISSUE)

_CONTENT = """content{__typename
   ...on Issue{number state stateReason url repository{nameWithOwner} labels(first:20){nodes{name}}
    closedByPullRequestsReferences(first:50, includeClosedPrs:true){pageInfo{hasNextPage} nodes{number state
     merged baseRefName repository{nameWithOwner}}}}
   ...on PullRequest{number state merged isDraft baseRefName url repository{nameWithOwner} labels(first:20){nodes{name}}}}"""
_STATUS = 'fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}'
ITEMS_Q = """query($org:String!,$n:Int!,$c:String){organization(login:$org){projectV2(number:$n){
 items(first:100, after:$c){pageInfo{hasNextPage endCursor} nodes{id createdAt %s %s}}}}}""" % (_STATUS, _CONTENT)
ITEM_Q = """query($id:ID!){node(id:$id){...on ProjectV2Item{id createdAt %s %s}}}""" % (_STATUS, _CONTENT)


def card_of(it, b):
    """The card dict of a project item node of board b, or None (no content, a draft item, or
    a repo the board does not run): {board, item, repo, n, kind, col, state, reason, merged,
    added (when the card came on the board, ISO text or None), draft,
    base (a PR's base branch), main (the repo's base branch, board.base_for), url,
    labels (the label names),
    prs: [(number, state, merged, base)] (an issue's closing PRs in its repo), prs_partial
    (True when the closing PR list has more pages than were read)}."""
    c = (it or {}).get('content') or {}
    kind = c.get('__typename')
    repo = (c.get('repository') or {}).get('nameWithOwner')
    if kind not in ('Issue', 'PullRequest') or repo not in b.repos or c.get('number') is None:
        return None
    refs = c.get('closedByPullRequestsReferences') or {}
    prs = [(int(p['number']), p.get('state'), bool(p.get('merged')), p.get('baseRefName'))
           for p in refs.get('nodes') or []
           if (p.get('repository') or {}).get('nameWithOwner') == repo and p.get('number') is not None]
    return dict(board=b.number, item=it.get('id'), added=it.get('createdAt'), repo=repo, n=int(c['number']),
                kind='issue' if kind == 'Issue' else 'pr', col=board.column(it.get('fieldValueByName')),
                state=c.get('state'), reason=c.get('stateReason'), merged=bool(c.get('merged')),
                draft=bool(c.get('isDraft')), base=c.get('baseRefName'), main=b.base_for(repo),
                url=c.get('url') or '', prs=prs,
                labels={(l or {}).get('name') for l in (c.get('labels') or {}).get('nodes') or []}, prs_partial=bool((refs.get('pageInfo') or {}).get('hasNextPage')))


def read_cards(gql, b):
    """Every card of board b's repos, any state."""
    out, cursor = [], None
    while True:
        items = gql(ITEMS_Q, org=b.owner, n=b.number, c=cursor)['organization']['projectV2']['items']
        out += [c for c in (card_of(it, b) for it in items['nodes']) if c]
        if not items['pageInfo']['hasNextPage']:
            return out
        cursor = items['pageInfo']['endCursor']


def read_card(gql, item, b):
    """The card of project item id item, read again now, or None (gone)."""
    return card_of(((gql(ITEM_Q, id=item) or {}).get('node')), b)


def takes_tickets(name):
    """True when the column with the Status name `name` accepts an open issue that leaves Needs
    Input (tangentswarm #832). Any column that the swarm does not know accepts it."""
    return bool(name) and name not in board.event_names(*NO_TICKET_COLS)


def _open_issue_target(c):
    from . import kept  # tangentswarm #981: an open PR keeps its work, with no closing link yet
    return board.ACTIVE if any(s == 'OPEN' for _, s, _, _ in c['prs']) or (c['repo'], c['n']) in kept.held() \
        else board.BACKLOG


PARTIAL = 'more PRs close it than one read shows (Codex on PR #309): left alone, a person looks'


def decide(c):
    """(rule, action, target, why) for a card in a column it does not belong in, else None.
    action: 'move' (target: a column), 'close' (close the issue as completed) or 'skip' (the
    card is in a wrong column, but the sweep cannot tell the right one: a line only). Pure.

    Codex on PR #309: a PR merged into a branch other than the repo's base branch is not done
    (as watchdog.done_target: In Progress), and a rule that needs an issue's closing PRs
    never acts on a list that was cut short."""
    col, n = c['col'], c['n']
    if col is None:
        if c['kind'] == 'issue' and c['state'] == 'OPEN':  # tangentswarm #1018
            return NO_STATUS, 'move', board.TRIAGE, f"open issue #{n} has an empty Status"
        return None  # a PR or a closed issue: the sanity check reports it
    if col == board.NEEDS_INPUT:
        return None  # it holds both kinds
    if c['kind'] == 'issue':
        if c['state'] != 'OPEN':
            if col == board.DONE:
                return None
            to = board.DONE if (c['reason'] or 'COMPLETED') == 'COMPLETED' else board.CANCELED
            if col == to:
                return None
            how = 'completed' if to == board.DONE else str(c['reason']).lower().replace('_', ' ')
            return CLOSED_ISSUE, 'move', to, f"issue #{n} is closed ({how}) but its card is in {col}"
        if col == board.BLOCKED and BLOCKED_LABEL in (c.get('labels') or ()):
            return None  # tangentswarm #432: it waits for its blockers; the unblock step moves it
        if col == board.CANCELED:
            return None  # tangentswarm #753: Michal can cancel an issue and leave it open on purpose
        if col in HOLD_ISSUE_COLS:
            return 'open-issue-parked', 'move', board.TRIAGE, f"open issue #{n} sits in {col}"
        if col in PR_FLOW_COLS:
            if c.get('prs_partial'):
                return 'open-issue-pr-col', 'skip', None, f"open issue #{n} sits in {col}; {PARTIAL}"
            return ('open-issue-pr-col', 'move', _open_issue_target(c),
                    f"open issue #{n} sits in {col}, a pull-request column")
        if col == board.DONE:
            merged = [p for p, _, m, base in c['prs'] if m and base == c['main']]
            if merged:
                return ('open-issue-done', 'close', board.DONE,
                        f"open issue #{n} sits in Done and PR #{merged[0]}, merged into {c['main']}, closes it")
            if c.get('prs_partial'):
                return 'open-issue-done', 'skip', None, f"open issue #{n} sits in Done; {PARTIAL}"
            elsewhere = [(p, base) for p, _, m, base in c['prs'] if m]
            if elsewhere:
                p, base = elsewhere[0]
                return ('open-issue-done', 'skip', None,
                        f"open issue #{n} sits in Done; PR #{p} was merged into {base}, not {c['main']}: "
                        "left alone, a person looks")
            return ('open-issue-done', 'move', _open_issue_target(c),
                    f"open issue #{n} sits in Done and no merged PR closes it")
        return None
    if col not in ISSUE_COLS:
        return None
    if c['state'] == 'OPEN':
        to = board.IN_PROGRESS if c['draft'] else board.AUTO_REVIEW
    elif not c['merged']:
        to = board.CANCELED
    else:
        to = board.DONE if c.get('base') == c['main'] else board.IN_PROGRESS
    state = (f"merged (into {c.get('base')})" if c['merged'] else
             'open' if c['state'] == 'OPEN' else 'closed')
    return 'pr-issue-col', 'move', to, f"{state} PR #{n} sits in {col}, an issue column"


def left_alone(gql, b, c, d):
    """True when rule d is not for card c: a card of a tracking-only board that is not opted in
    (tangentswarm #1017). Its labels are read now."""
    return d[0] not in SYNC_RULES and tracking.read_alone(gql, b, c['repo'], c['n'])


def done_labels_due(c):
    """tangentswarm #787: the Done labels card c still carries while it is in Done and done
    (a merged PR, or an issue closed as completed), else []. Pure."""
    if c['col'] != board.DONE:
        return []
    if c['kind'] == 'pr':
        done = c['merged']
    else:
        done = c['state'] == 'CLOSED' and (c['reason'] or 'COMPLETED') == 'COMPLETED'
    from . import donelabels
    return sorted(donelabels.done_labels(c.get('labels') or ())) if done else []


def default_unlabel(gql, sh=None):
    def unlabel(c):
        from . import donelabels, tick
        return donelabels.drop(gql, sh or (lambda argv: tick.sh(argv, check=True).stdout), c['repo'], c['n'],
                               donelabels.PR if c['kind'] == 'pr' else donelabels.ISSUE)[0]
    return unlabel


def unlabel_done(c, apply, unlabel, record):
    """Remove the Done labels of card c (done_labels_due). Returns the line to log."""
    name, due = f"{c['repo']}#{c['n']}", ', '.join(done_labels_due(c))
    if not apply:
        return f"would remove {due} from {name} (done-labels)"
    try:
        removed = unlabel(c)
    except Exception as e:  # nothing is recorded: the next pass tries again
        return f"{name} (done-labels): removing {due} failed: {type(e).__name__}: {str(e)[:200]}"
    if not removed:
        return f"{name} (done-labels): nothing removed (changed since the read); the next pass looks again"
    line = f"removed {', '.join(removed)} from {name} (done-labels): it is done"
    record(line, c)
    return line


def hold_test(now=None):
    """held(card): True for an open issue with a launch in flight (a platform launch record,
    or a queued or running tslaunch)."""
    from . import tslaunch, slots
    from .watchdog import launching_issues
    now = time.time() if now is None else now
    plat = launching_issues(slots.load(), now)
    flying = tslaunch.in_flight()

    def held(c):
        if c['kind'] != 'issue' or c['state'] != 'OPEN':
            return False
        return c['n'] in plat if c['repo'] == PLATFORM else (c['repo'], c['n']) in flying
    return held


def too_new(c, now=None):
    """True for a card with an empty Status that came on the board less than
    webhook.NEW_ISSUE_GRACE s ago: its filer can still set the Status (tangentswarm #502)."""
    from . import webhook
    if c['col'] is not None or not c.get('added'):
        return False
    at = datetime.fromisoformat(c['added'].replace('Z', '+00:00')).timestamp()
    return (time.time() if now is None else now) - at < webhook.NEW_ISSUE_GRACE


def lock_path():
    from . import alerts
    return Path(alerts.STATE).with_name('colsweep.lock')  # read at call time: tests move STATE


@contextlib.contextmanager
def _locked(path=None, wait=True):
    """The pass lock. wait False: BlockingIOError at once when another pass has it."""
    path = path or lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def default_move(g, sh=None):
    def move(c, to, b):
        board.move_card(g, c['item'], to, sh, n=c['n'], b=b, repo=c['repo'], kind=c['kind'], frm=c['col'],
                        **({'no_status': True} if c['col'] is None else {}))
    return move


def default_close(sh=None):
    def close(c, why):
        from . import tick
        from .webhook import NOTE_MARK
        (sh or (lambda argv: tick.sh(argv, check=True)))(
            ['gh', 'issue', 'close', str(c['n']), '-R', c['repo'], '--reason', 'completed', '--comment',
             f"Closed by the column sweep (tangentswarm #265): {why}.\n\n{NOTE_MARK}"])
    return close


def act(gql, c, b, d, apply, move, close, record):
    """Run the action d = decide(c) after a fresh read of the card. Returns the line to log."""
    rule, action, to, why = d
    name = f"{c['repo']}#{c['n']}"
    if action == 'skip':
        return f"{name} ({rule}): {why}"
    what = f"close {name}" if action == 'close' else f"move {name} {c['col'] or '(no Status)'} -> {to}"
    if action == 'move' and not b.option.get(to):
        return f"{name} ({rule}): {why}; Project {b.number} has no {to} column: left alone"
    if not apply:
        return f"would {what} ({rule}): {why}"
    fresh = read_card(gql, c['item'], b)  # AGENTS.md class 1: the card can move between the read and now
    if not fresh or fresh['col'] != c['col'] or fresh['state'] != c['state'] or decide(fresh) != d:
        now = 'gone' if not fresh else f"now in {fresh['col'] or 'no column'} ({str(fresh['state']).lower()})"
        return f"{name} ({rule}): changed since the read ({now}): skipped; the next pass looks again"
    try:
        if left_alone(gql, b, fresh, d):
            return f"{name}: {tracking.why(b, c['repo'], c['n'])}"
        if action == 'close':
            close(fresh, why)
        elif to == board.BACKLOG:
            from . import closeanswer, kept
            # tangentswarm #987: the answer that closed its last PR keeps it open: a hold column
            line = closeanswer.sweep_hold(gql, None, c['repo'], c['n'], c['item'], b, lambda x, y, col: move(x, col, y))
            if line:
                if line.startswith('moved '):  # AGENTS.md class 3: only a move that was made
                    record(f"{line} ({rule})", c)
                return f"{line} ({rule})"
            # tangentswarm #981: a hold written since the read
            if not kept.unless_held(c['repo'], c['n'], lambda: move(fresh, to, b))[0]:
                return f"{name} ({rule}): an open PR keeps its work now: skipped; the next pass looks again"
        else:
            move(fresh, to, b)
    except Exception as e:  # nothing is recorded: the next pass tries again
        return f"{name} ({rule}): {what} failed: {type(e).__name__}: {str(e)[:200]}"
    done = f"closed {name}" if action == 'close' else f"moved {name} {c['col'] or '(no Status)'} -> {to}"
    record(f"{done} ({rule}): {why}", c)
    return f"{done} ({rule}): {why}"


def _record(text, c):
    from . import alerts
    alerts.record('colsweep', text, pr=c['n'], repo=c['repo'])


def run(gql, apply=False, boards=None, held=None, move=None, close=None, record=None, g=None, sh=None,
        lock=None, unlabel=None):
    """One pass over every board. Returns the lines to log. A board whose read fails is
    skipped with one line. unlabel(card): removes the Done labels, returns the names removed."""
    move = move or default_move(g if g is not None else {'gql': gql}, sh)
    close = close or default_close(sh)
    unlabel = unlabel or default_unlabel(gql, sh)
    record = record or _record
    with _locked(lock):
        held = held or hold_test()
        lines = []
        for b in board.BOARDS if boards is None else boards:
            if b.manager:  # tangentswarm #220: a manager bot runs its own flow
                continue
            try:
                cards = read_cards(gql, b)
            except Exception as e:
                lines.append(f"Project {b.number} not read: {type(e).__name__}: {str(e)[:160]}")
                continue
            for c in cards:
                if done_labels_due(c):  # tangentswarm #787
                    lines.append(unlabel_done(c, apply, unlabel, record))
                d = decide(c)
                if not d:
                    continue
                try:
                    if left_alone(gql, b, c, d):
                        continue
                except Exception as e:  # not known: the next pass tries again
                    lines.append(f"{c['repo']}#{c['n']} ({d[0]}): its labels were not read: {type(e).__name__}: {str(e)[:160]}")
                    continue
                lines.append(_one(gql, c, b, d, apply, held, move, close, record))
        return lines or ['every card is in a valid column']


def _one(gql, c, b, d, apply, held, move, close, record):
    """act() on card c, unless it must wait. Returns the line to log."""
    if held(c):
        return f"{c['repo']}#{c['n']} ({d[0]}): {d[3]}; a launch is in flight: left alone"
    if too_new(c):
        return f"{c['repo']}#{c['n']} ({d[0]}): {d[3]}; the card is new: the next pass looks again"
    return act(gql, c, b, d, apply, move, close, record)


def repair_empty(gql, items, b, held=None, move=None, record=None, g=None, sh=None, lock=None):
    """tangentswarm #1018: the open-issue-no-status rule on the project items (ids) of board b
    that a board sync found with an empty Status. Each card is read now: one that has a Status
    by now is left alone. Returns the lines to log, or None when another pass has the lock
    (nothing was looked at: try again)."""
    if b.manager or not items:
        return []
    move = move or default_move(g if g is not None else {'gql': gql}, sh)
    try:
        with _locked(lock, wait=False):
            held, lines = held or hold_test(), []
            for item in items:
                try:
                    c = read_card(gql, item, b)
                    d = decide(c) if c else None
                    if d and d[0] == NO_STATUS:
                        lines.append(_one(gql, c, b, d, True, held, move, None, record or _record))
                except Exception as e:  # one bad read does not stop the other cards
                    lines.append(f"{item} ({NO_STATUS}): {type(e).__name__}: {str(e)[:160]}")
            return lines
    except BlockingIOError:
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-colsweep', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--apply', action='store_true', help='move the cards and close the issues')
    a = ap.parse_args(argv)
    from .advance import hr_gate
    g = hr_gate()
    for ln in run(g['gql'], apply=a.apply, g=g):
        print(ln)
    return 0


if __name__ == '__main__':
    sys.exit(main())
