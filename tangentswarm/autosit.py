"""swarm-autosit: a PR that sits in Auto Review too long is re-checked and reported (tangentswarm #200). No AI.

On 2026-12-04 Michal found platform #646 (in Auto Review for about four days) and #662
(about two and a half days), both with a clean Codex review and no later update. Nothing
noticed them. tangentswarm.sitting (#182) does not watch Auto Review.

Each run reads every swarm board (Project 4 and Project 6). For each open PR in Auto Review,
its stay starts at the latest of three times: when the card entered the column (the updatedAt
of its Status value), the date of its last commit, and the run that first saw its current
head (a new push is movement, also a push of old commits: Codex on PR #223). A PR whose
stay is longer than HOURS (one config value: [sitting] auto_review_hours in config.toml,
default 4) has stalled. For each stalled PR the run does three things:

  1. Re-check: it queues `swarm-advance --minbot N` (with `--repo R` off the platform repo)
     for the swarm-promoted daemon, which runs it under the serial lock. That is the MinBot
     step. On the platform board a pass does not move the card: it stays in Auto Review and
     waits for its Merging turn (the Merging place, tangentswarm #211, #381); an open Codex
     thread on the head or a conflict with main sends the PR back to rework (tangentswarm
     #102). On a board without staging a pass moves the card to Ready, or to Human Review
     when it has the human-review label (tangentswarm #210). It is queued on every run while
     the PR still sits there.
  2. Reason: it reads the PR and runs the same MinBot check (advance.minbot_check; on a board
     without staging boardflow.gate_problem), so the report says why the PR is still there.
  3. Report: one combined report per run of the new stalls goes to Michal right away, through
     the stall webhook (sitting.deliver: the stall URL, else a swarmbot wake). Each report is
     also an events DB row of kind 'auto-review-sitting'.

Waiting is not stuck (tangentswarm #211): with the Merging place on, a platform PR that passed
its MinBot check on its current head waits in Auto Review for the place. It gets no re-check
and no report, only a log line that says it waits.

No repeats: the state file autosit.json (beside the watchdog state) keeps each reported stay
by board, repo, number, head and start time. A stay is reported again only after the PR moves
or gets a new push and then stalls again. A PR that leaves Auto Review is forgotten; a board
whose read fails keeps its keys. Keys are marked only after a delivered report. The same
file keeps the head of each Auto Review PR and when a run first saw it.

The watchdog thread of swarm-promoted runs it at startup and then every EVERY s
(SWARM_AUTOSIT_EVERY, default 1800).

    swarm-autosit            dry run: print the stalled PRs and the report; queue nothing
    swarm-autosit --apply    queue the re-checks, send the report and remember the PRs
"""
import argparse
import hashlib
import os
import sys
import time
from pathlib import Path

from . import board, localcfg, sitting, tracking
from . import config as _config

HOURS = float(_config.get('sitting', 'auto_review_hours', default=4))
EVERY = int(os.environ.get('SWARM_AUTOSIT_EVERY', '1800'))
KIND = 'auto-review-sitting'

ITEMS_Q = """query($org:String!,$n:Int!,$c:String){organization(login:$org){projectV2(number:$n){
 items(first:100, after:$c, query:"is:pr is:open"){pageInfo{hasNextPage endCursor} nodes{id
  fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId updatedAt}}
  content{__typename ...on PullRequest{number title state url isDraft headRefOid repository{nameWithOwner}
   commits(last:1){nodes{commit{committedDate}}}}}}}}}}"""


def prs_from_board(gql, b, org=None):
    """[{board, repo, number, title, url, head, since}] of the open PRs of board b's repos in
    Auto Review. since: the start of the stay (epoch s), the later of the Status time and the
    last commit date. A PR with no Status time is skipped."""
    out, cursor = [], None
    while True:
        d = gql(ITEMS_Q, org=org or b.owner, n=b.number, c=cursor)
        items = d['organization']['projectV2']['items']
        for it in items['nodes']:
            c = it.get('content') or {}
            repo = (c.get('repository') or {}).get('nameWithOwner')
            st = it.get('fieldValueByName') or {}
            if (c.get('__typename') != 'PullRequest' or c.get('state') != 'OPEN' or repo not in b.repos
                    or board.column(st) != board.AUTO_REVIEW):
                continue
            since = sitting.ts(st.get('updatedAt'))
            if since is None or tracking.read_alone(gql, b, repo, c['number']):  # tangentswarm #1017
                continue
            commit = (((c.get('commits') or {}).get('nodes') or [{}])[-1] or {}).get('commit') or {}
            pushed = sitting.ts(commit.get('committedDate'))
            out.append(dict(board=b.number, repo=repo, number=c['number'], title=c.get('title') or '',
                            url=c.get('url') or f"https://github.com/{repo}/pull/{c['number']}",
                            head=c.get('headRefOid') or '', since=max(since, pushed or 0)))
        if not items['pageInfo']['hasNextPage']:
            return out
        cursor = items['pageInfo']['endCursor']


def stalled(prs, now, hours=None):
    """The PRs whose stay is past the threshold, the oldest first."""
    limit = (HOURS if hours is None else hours) * 3600
    return sorted((p for p in prs if now - p['since'] >= limit), key=lambda p: (p['since'], p['repo'], p['number']))


def key(p):
    """One key per stay: the PR, its head and the start of the stay."""
    return f"{p['board']}:{p['repo']}#{p['number']}:{p['head'][:12]}:{int(p['since'])}"


def recheck_args(p):
    """The swarm-advance arguments of the MinBot re-check of PR p."""
    from .advance import REPO
    return ['--minbot', str(p['number'])] + ([] if p['repo'] == REPO else ['--repo', p['repo']])


NEXT = {
    'conflict': 'the re-check sends it back to rework',
    'threads': 'the re-check sends it back to rework',
    'question': f'it waits for an answer from {localcfg.HUMAN}',
    'draft': 'it is a draft; its worker must mark it ready',
    'head': 'its head moved; the re-check uses the new head',
    'startup': f'{localcfg.HUMAN} is told; the checks must be started again on GitHub',
}


# tangentswarm #411: what a pass of the re-check does. Under the Merging place (#211, #381) a
# platform pass does not move the card to Ready: it waits in Auto Review for its Merging turn.
PASS_PLATFORM = ("MinBot check now: it passes; the PR stays in Auto Review and waits for its Merging "
                 "turn, unless an hr-gate row (1, 2, 3 or 5) fails")
PASS_NO_STAGING = ("MinBot check now: it passes; the re-check moves it to Ready "
                   "(to Human Review when it has the human-review label)")


def reason(gql, p, runs=None):
    """Why PR p is still in Auto Review, in one plain sentence: the MinBot check now. runs:
    the check-run reader (advance.check_runs; tests pass a fake)."""
    from . import advance as A
    try:
        d = A.codex_details(gql, p['number'], p['repo'])
        if p['repo'] != A.REPO:
            from .boardflow import gate_problem
            why = gate_problem(d, p['head'], p['repo'])
            return (f"MinBot check now: {why}" if why else PASS_NO_STAGING)
        fail = A.minbot_check(d, p['head'], p['repo'], runs=runs)
    except Exception as e:
        return f"MinBot check not read ({type(e).__name__}: {str(e)[:120]})"
    if fail is None:
        return PASS_PLATFORM
    kind, why = fail
    nxt = NEXT.get(kind)
    return f"MinBot check now: {why}" + (f"; {nxt}" if nxt else '')


def line(p, now, why):
    where = f"{p['repo']}#{p['number']} {p['title']}".strip()
    return (f"- {where}: in Auto Review for {sitting.age(now - p['since'])} with no move or push "
            f"(head {p['head'][:8] or '-'}). {why}. {p['url']}")


def text(new, now, whys, hours=None):
    """The one combined report of a run."""
    h = HOURS if hours is None else hours
    top = (f"{len(new)} pull request(s) sit in Auto Review longer than {h:g} h with no move or push "
           "(tangentswarm #200). A MinBot re-check is queued for each:")
    return '\n'.join([top] + [line(p, now, whys[key(p)]) for p in new])


def state_path():
    from . import alerts
    return Path(alerts.STATE).with_name('autosit.json')  # read at call time: tests move STATE


def queue_recheck(args):
    from .advance import queue_self
    return queue_self(args)


def pr_id(p):
    return f"{p['board']}:{p['repo']}#{p['number']}"


def track_heads(prs, heads, now, read):
    """Codex on PR #223: a push of old commits has an old commit date, so the commit date alone
    does not restart the stay. heads ({pr_id: [head, seen]}) keeps the head of each Auto Review
    PR and when a run first saw it change (0 for the head of the first sight: no push time is
    known). A new head starts the stay at now. Returns the new heads map: the PRs that left are
    forgotten, only on the boards read."""
    out = {k: v for k, v in heads.items() if int(k.split(':', 1)[0]) not in read}
    for p in prs:
        old = heads.get(pr_id(p))
        seen = (old[1] if old[0] == p['head'] else now) if old else 0
        out[pr_id(p)] = [p['head'], seen]
        p['since'] = max(p['since'], seen)
    return out


def waits_for_place(p):
    """tangentswarm #211: the waiting record if PR p passed its MinBot check on its head and
    waits in Auto Review for the Merging place (it is not stuck), else None."""
    from . import stagingplace
    from .advance import REPO
    if p['repo'] != REPO:
        return None
    return stagingplace.waiting_on(p['number'], p['head'])


def run(gql, now, apply=False, send=None, queue=None, why=None, hours=None, path=None, waits=None):
    """One run: read, re-check, find the reasons, report. Returns the lines to log.
    send(body, k, now) -> (delivered, note); queue(args) -> note; why(p) -> reason text;
    waits(p) -> the Merging place record of a PR that waits for the place (not a stall).
    A dry run reads the state but saves nothing."""
    failed, prs, read = {}, [], set()
    for b in board.BOARDS:
        try:
            prs += prs_from_board(gql, b)
            read.add(b.number)
        except Exception as e:
            failed[b.number] = f"{type(e).__name__}: {str(e)[:200]}"
    read -= set(failed)  # tangentswarm #594: a project with two parts counts as read when both were
    lines = [f"Project {b} not read: {err}" for b, err in sorted(failed.items())]
    path = path or state_path()
    with sitting._locked(path) as d:
        old = d['reported']
        old_heads = d.get('heads') if isinstance(d.get('heads'), dict) else {}
        heads = track_heads(prs, old_heads, now, read)
        found = stalled(prs, now, hours)
        for p in [p for p in found if (waits or waits_for_place)(p)]:  # tangentswarm #211
            found.remove(p)
            lines.append(f"{p['repo']}#{p['number']}: waits for the Merging place on {p['head'][:8]} "
                         f"({sitting.age(now - p['since'])} in Auto Review): not stuck, no re-check")
        for p in found:
            ref = f"{p['repo']}#{p['number']}"
            if apply:
                lines.append(f"{ref}: re-check swarm-advance {' '.join(recheck_args(p))}: "
                             + (queue or queue_recheck)(recheck_args(p)))
            else:
                lines.append(f"{ref}: would queue swarm-advance {' '.join(recheck_args(p))}")
        new = [p for p in found if key(p) not in old]
        delivered = True
        if not new:
            lines.append(f"{len(found)} PR(s) in Auto Review past {HOURS if hours is None else hours:g} h, nothing new")
        else:
            whys = {key(p): (why or (lambda x: reason(gql, x)))(p) for p in new}
            body = text(new, now, whys, hours)
            lines += body.splitlines()
            if not apply:
                return lines + ['dry run: not sent']
            k = hashlib.sha1('\n'.join(sorted(key(p) for p in new)).encode()).hexdigest()[:12]
            delivered, note = (send or (lambda b_, k_, n_: sitting.deliver(b_, k_, n_, kind=KIND)))(body, k, now)
            lines.append(note)
        if not apply:
            return lines
        cur = {key(p) for p in found}
        # forget the stays that ended (only on the boards read), keep the rest, mark the new
        keep = {k: v for k, v in old.items() if k in cur or int(k.split(':', 1)[0]) not in read}
        if delivered:  # a failed report is not marked: the next run tries again
            keep.update({key(p): 'reported' for p in new})
        if keep != old or heads != old_heads:  # the heads are saved also after a failed report
            d['reported'], d['heads'] = keep, heads
            sitting._save(path, d)
        return lines


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-autosit', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--apply', action='store_true', help='queue the re-checks, send the report, remember the PRs')
    a = ap.parse_args(argv)
    from .advance import hr_gate
    for ln in run(hr_gate()['gql'], time.time(), apply=a.apply):
        print(ln)
    return 0


if __name__ == '__main__':
    sys.exit(main())
