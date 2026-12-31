"""An issue whose duplicate PR was closed waits for the PR that keeps its work (tangentswarm #981).

2026-12-29: platform #1416 had two draft PRs. minbot answered on #1446: "Keep the test-selection
work in #1441 and close #1446". The close put #1416 back in Backlog, because #1441 had no closing
link to it yet, and the launcher opened a third PR (#1448) 25 s later.

The rule now: when a PR is closed without a merge, and an answer on it names another open PR of the
same repo as the one that keeps the work, its issue stays in Active. The launch pickers read only
Backlog, so nothing starts it. A record (kept.json, keyed by owner/repo#N) names the kept PR.

  who decides   only the words of the human or of the board's owner bot (webhook.answer_said).
                A worker's question that lists the options is no answer. The newest comment that
                says where the work is wins; a "not a duplicate of #N" ends the search.
  the end       the kept PR closes the issue: from then on it is the issue's own PR, and the code
                that handles those needs no record. When the kept PR merges or closes and no open
                PR closes the issue, the issue goes to Backlog (release). When the kept PR was
                itself closed as a duplicate, the issue waits for the next kept PR (kept_pr
                follows the whole chain, whatever the order of the close events).
  by hand       a person who moves the card to Backlog starts it: no launch check reads the record.

settle() makes the whole decision for one issue under the lock of the records, for the webhook and
for the watchdog sweep (release, for an event that was lost). Every other swarm move of an issue to
Backlog goes through unless_held(). A move by hand does not.
"""
import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path

from . import board, tracking

COMMENTS_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
 pullRequest(number:$n){comments(last:50){nodes{body author{__typename login}}}}}}"""
KEPT_STATE_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
 kept: issueOrPullRequest(number:$n){__typename ...on PullRequest{state}}}}"""


# -- the words (pure) -----------------------------------------------------------------------------

_REF = (r'(?:https://github\.com/(?P<url>[\w.-]+/[\w.-]+)/pull/|(?P<repo>[\w.-]+/[\w.-]+)?#)(?P<n>\d+)\b')
_PR = r'(?:the\s+)?(?:open\s+|draft\s+)?(?:PR\s+|pull\s+request\s+)?'
_KEEPS = [re.compile(p.replace('REF', _PR + _REF), re.I) for p in (
    r'\bkeep(?:ing)?\b(?:[^#]{0,120}\b(?:in|on))?\s+REF',                # keep the work in #1441
    r'\b(?:duplicates?(?:\s+PR)?(?:\s+of)?|superseded\s+by|replaced\s+by|continued\s+in|folded\s+into|'
    r'in\s+favou?r\s+of)\s+REF',                                          # a duplicate of #1441
    r'\bwork\b[^#]{0,60}\b(?:is|stays|goes|continues|lives)\b[^#]{0,30}\bin\s+REF',  # its work is already in #1441
    r'\bPR\s+(?:for\s+(?:it|this|#\d+)\s+)?is\s+REF',                    # its PR is #1441
    r'REF\s+(?:is\s+the\s+PR\b|keeps\b|already\s+(?:does|has|covers|fixes)\b)',  # #1441 is the PR for #1416
)]
_CLAUSE = re.compile(r'[.!?;:](?=\s|$)|\n')  # never inside a URL
_NOT = re.compile(r"\b(?:not|never|no\s+longer)\b|n['\u2019]t\b", re.I)


def named(body, repo, pr):
    """(PR numbers, said) of one comment on PR repo#pr: the other PRs of repo that it names as the
    one that keeps the work, in order. said: it speaks about that at all (a denial too)."""
    out, denied = [], False
    text = '\n'.join(l for l in (body or '').splitlines() if not l.lstrip().startswith('>'))
    for clause in _CLAUSE.split(re.sub(r'[*`]', '', text)):
        for rx in _KEEPS:
            for m in rx.finditer(clause):
                r, n = m.group('url') or m.group('repo') or repo, int(m.group('n'))
                if r.lower() != repo.lower() or n == int(pr):  # AGENTS.md class 4: another repo's number
                    continue
                if _NOT.search(clause[:m.start()].rsplit(',', 1)[-1]):
                    denied = True
                elif n not in out:
                    out.append(n)
    return out, bool(out) or denied


# -- the records ----------------------------------------------------------------------------------

def store_path():
    from . import paths
    return Path(os.environ.get('SWARM_KEPT') or paths.state_dir() / 'kept.json')


@contextlib.contextmanager
def _locked():
    """The lock of the records. Not reentrant: nothing inside may take it again."""
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f'{path}.lock', 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _save(d):
    """Write the records atomically, inside the lock."""
    path = store_path()
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, path)


def load():
    """{'owner/repo#N': {repo, n, item, closed, kept, at}}: the issues that wait for a kept PR."""
    try:
        d = json.loads(store_path().read_text())
    except (OSError, ValueError):
        return {}
    return {k: r for k, r in d.items() if isinstance(r, dict) and {'repo', 'n', 'item', 'kept'} <= set(r)} \
        if isinstance(d, dict) else {}


def key(repo, n):
    return f'{repo}#{int(n)}'


def _rec(repo, n, item, closed, kept):
    return dict(repo=repo, n=int(n), item=item, closed=int(closed), kept=int(kept), at=time.time())


def hold(repo, n, item, closed, kept):
    """Record that issue repo#n waits for PR kept, since PR closed was closed."""
    with _locked():
        d = load()
        d[key(repo, n)] = _rec(repo, n, item, closed, kept)
        _save(d)


def held():
    """{(repo, n)} of the issues that wait for a kept PR."""
    return {(r.get('repo'), r.get('n')) for r in load().values()}


# -- GitHub ---------------------------------------------------------------------------------------

def pr_state(gql, repo, n):
    """OPEN, CLOSED or MERGED, read now; None when repo#n is no PR."""
    owner, name = repo.split('/')
    d = gql(KEPT_STATE_Q, owner=owner, name=name, n=int(n))
    node = ((d or {}).get('repository') or {}).get('kept') or {}
    return node.get('state') if node.get('__typename') == 'PullRequest' else None


def answer(gql, repo, pr):
    """The PRs that the newest answer on the closed PR repo#pr names as the ones that keep its work,
    in order; [] when none does. A failed read raises: the outcome is unknown."""
    from .webhook import answer_said
    owner, name = repo.split('/')
    d = gql(COMMENTS_Q, owner=owner, name=name, n=int(pr))
    node = ((d or {}).get('repository') or {}).get('pullRequest') or {}
    for c in reversed((node.get('comments') or {}).get('nodes') or []):
        if answer_said(c, repo):
            prs, said = named(c.get('body'), repo, pr)
            if said:
                return prs
    return []


def kept_pr(gql, repo, pr, ended=()):
    """The open PR of repo that keeps the work of the closed PR repo#pr, or None.

    Codex on PR #984: a named PR that was closed too is followed to the PR that its own answer names,
    and so on: its close event may have come before this one, when there was no hold to pass on. Each
    PR is read once, so a circle ends. A merged PR ends its branch: its work is done. ended: PRs
    that were seen to end, never the result."""
    todo, seen = [int(pr)], {int(pr)}
    while todo:
        after = []
        for n in answer(gql, repo, todo.pop(0)):
            if n in seen:
                continue
            seen.add(n)
            state = pr_state(gql, repo, n)
            if state == 'OPEN' and n not in ended:
                return n
            if state == 'CLOSED':
                after.append(n)
        todo = after + todo
    return None


def settle(gql, repo, n, item, b, move, launching, closed=None, dry=False, sh=None):
    """_settle, then the step that must run outside its lock: an issue that an answer holds in
    Discuss gets its blocker, if the answer names one (closeanswer.block, tangentswarm #987).
    move(card, b, column) moves the card out of the column it is in. Returns the line to log."""
    from . import closeanswer
    line, answer_ = _settle(gql, repo, n, item, b, move, launching, closed, dry)
    more = closeanswer.block(gql, sh, repo, n, item, b, answer_, move) if answer_ else None
    return f'{line}; {more}' if more else line


def _settle(gql, repo, n, item, b, move, launching, closed, dry):
    """The one decision about issue repo#n (its card item on board b) after a PR of it ended: it
    stays in Active while an open PR keeps its work, else it goes to Backlog. When the answer that
    closed its last PR keeps it open, it goes to a hold column instead (closeanswer.kept).
    closed: the PR that was closed now, if any. launching(card): a launch is in flight.

    Codex on PR #984: all of it runs under the lock of the records, so no other handler writes a
    hold between the last read and the move. A valid hold stays, whichever PR was closed. When there
    is none, the answers on every closed PR of the issue count, not only on this one, so the order
    of the close events does not matter. A record is written before the state of its kept PR is read
    (again), and it goes only after the move. Returns (the line to log, the answer that put the issue
    in Discuss or None); a failed step raises."""
    from . import closeanswer, colsweep
    name, k = f'{repo}#{n}', key(repo, n)
    with _locked():
        d = load()
        rec, ended = d.get(k), {}  # ended: {kept PR: its state}

        def over():
            """The state of the record's kept PR when it has ended, else None (open, or not known)."""
            state = pr_state(gql, repo, rec['kept'])
            if state in ('CLOSED', 'MERGED'):
                ended[rec['kept']] = state
            return ended.get(rec['kept'])

        def end():
            if d.pop(k, None) is not None and not dry:
                _save(d)

        def stop(c):
            """Why the card stays where it is, or None."""
            if not c or c['kind'] != 'issue':
                return f'{name} has no card on Project {b.number}: left alone'
            if c['state'] != 'OPEN' or c['col'] != board.ACTIVE:
                return f"{name} is {str(c['state']).lower()} in {c['col'] or 'no column'}: left alone"
            if c.get('prs_partial'):
                return f'{name}: {colsweep.PARTIAL}'
            # Codex on PR #686: a PR that was reopened since its close event is open here
            own = [(p, s) for p, s, _, _ in c['prs'] if s == 'OPEN' or (s == 'MERGED' and p in ended)]
            return f'{name} stays in Active: {own[0][1].lower()} PR #{own[0][0]} closes it' if own else None

        live = bool(rec) and not over()
        c = colsweep.read_card(gql, item, b)
        why = stop(c)
        if why:
            if not live or not c or c['state'] != 'OPEN':
                end()
            return why, None
        while True:
            if live:
                return f"{name} stays in Active: open PR #{rec['kept']} keeps its work", None
            closes = {p for p, s, _, _ in c['prs'] if s == 'CLOSED'} | {p for p, s in ended.items() if s == 'CLOSED'}
            closes |= {int(p) for p in (closed, (rec or {}).get('closed')) if p}
            for pr in sorted(closes, reverse=True):
                kept = kept_pr(gql, repo, pr, ended)
                if kept:
                    break
            else:
                break
            rec = d[k] = _rec(repo, n, item, pr, kept)
            if not dry:
                _save(d)
            live = not over()
        if launching(c):
            return f'{name}: a launch is in flight: left alone', None
        # tangentswarm #987: the answer on the PR that closed last, whichever event this is
        said, before = closeanswer.kept(gql, repo, n, closes), closeanswer.basis(c)
        c = colsweep.read_card(gql, item, b)  # AGENTS.md class 1: the reads above took time
        why = stop(c)
        if why:
            end()
            return why, None
        if closeanswer.basis(c) != before:  # another PR closed since: its own event or the sweep decides
            return f'{name}: its PRs changed during the reads: left alone', None
        to = closeanswer.hold_col(c) if said else board.BACKLOG
        because = closeanswer.why(said) if said else 'no open PR closes it or keeps its work'
        if not b.option.get(to):
            end()
            return f'{name}: Project {b.number} has no {to} column: left alone', None
        if dry:
            return f'would move {name} Active -> {to}: {because}', None
        if tracking.read_alone(gql, b, repo, n):  # tangentswarm #1017: opted out during the reads
            end()
            return tracking.why(b, repo, n), None
        move(c, b, to)
        end()
        return f'moved {name} Active -> {to}: {because}', said if to == board.DISCUSS else None


def unless_held(repo, n, fn):
    """(True, fn()) when repo#n waits for no kept PR, else (False, None). fn moves the issue to
    Backlog. It runs under the lock, so no hold is written between this check and the move."""
    with _locked():
        return (False, None) if key(repo, n) in load() else (True, fn())


def release(gql, move, launching, only=None, dry=False, sh=None):
    """End the holds whose kept PR is not open any more (settle). only: (repo, PR), that kept PR
    alone. Returns the lines to log; raises the first error after every record had its turn. A
    failed one keeps its record, so it is tried again."""
    lines, failed = [], None
    for rec in load().values():
        repo, n, kept = rec['repo'], rec['n'], rec['kept']
        b = board.for_repo(repo)
        if (only and (repo, kept) != tuple(only)) or b is None or b.manager:
            continue
        try:
            if tracking.read_alone(gql, b, repo, n):  # tangentswarm #1017
                continue
            if pr_state(gql, repo, kept) in ('CLOSED', 'MERGED'):  # else open, or not known: it waits
                lines.append(settle(gql, repo, n, rec['item'], b, move, launching, dry=dry, sh=sh))
        except Exception as e:
            failed = failed or e
            lines.append(f'{repo}#{n}: the hold was not checked: {type(e).__name__}: {str(e)[:160]}')
    if failed is not None:
        failed.kept_lines = lines
        raise failed
    return lines
