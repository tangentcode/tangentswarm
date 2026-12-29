"""A swarm doubt about a Backlog issue goes to Needs Input (tangentswarm #517, #651).

2026-12-13 (#517): the swarm started workers on platform #78, #79 and #80, and an open PR
already did them. 2026-12-16 (#651): the first fix held platform #1007 and #1008 silently in
Backlog because tangentswarm #649 only named them as examples. Michal: "if the swarm has an
issue with something, it can go to needs input or triage."

The rule now:

  - Only a closing link counts. An open PR covers an issue owner/repo#N only when its own
    closing references (Fixes/Closes #N, same repo or cross-repo) name N. A mention in a PR
    body or in the body of another issue is no link.
  - A PR in the issue's own repo that closes N is the issue's own PR (a launch that runs
    again, a draft). The code before this module handles it (slots.taken_issues, the
    launchers): no doubt from this check.
  - tangentswarm #988: when that PR closes other issues too, N is taken by it. The PR was
    launched for one of them, so N waits in Backlog with no question and gets no second worker.
  - A PR in another repo that closes N is a doubt. The swarm does not start the issue. It
    posts one question on the issue (stophook.QUESTION_MARK, so the Needs Input router reads
    it as the card's question) and moves the card Backlog -> Needs Input. The board owner
    answers like any other Needs Input question.
  - The answer releases it: a card that the owner moves from Needs Input to Backlog (or
    Active) starts, as long as no new covering PR came since the question. A new PR asks
    again. Any other column (Blocked, Triage, no card) is no start.

There is no override label and no silent hold in Backlog.

Two checks, as in blockers.py:

  pick time    the Backlog pickers (advance.Advance.signal for Project 4, p6merge.backlog_pull
               for Project 6) skip a covered issue and ask the question. A GraphQL read gives
               the open PRs of each repo; it is cached for TTL s (keyed by owner/repo) and made
               only when a slot is free. tangentswarm #957: the issue's own repo is read alone,
               and the other repos with ONE aliased query (read_many). One query for each repo
               was 699 of the 2766 gh process chains that swarm-promoted started in an hour.
  launch time  launcher.Launcher.launch and tslaunch.TSLauncher.launch read again (max_age 0)
               right before anything is made, and raise Covered (nothing made). An issue that
               was asked about and answered starts only when a fresh read of its card shows
               it in Backlog or Active.

A read that fails holds the issue for that pass and is not cached: the outcome is unknown.

SWARM_COVERED=0 turns both checks off.
"""
import contextlib
import fcntl
import json
import os
import time
from pathlib import Path

TTL = int(os.environ.get('SWARM_COVERED_TTL', '600'))  # s a cached read is used by the pickers
MARK = '<!-- swarm-covered -->'

_PRS = """pullRequests(states:OPEN, first:50, after:$c){pageInfo{hasNextPage endCursor} nodes{number
  closingIssuesReferences(first:20){nodes{number repository{nameWithOwner}}}}}"""
_FIRST = _PRS.replace(', after:$c', '')  # the first page, for the query of many repos
BATCH = 30  # repos in one aliased query
PRS_Q = "query($owner:String!,$name:String!,$c:String){repository(owner:$owner,name:$name){%s}}" % _PRS
CARD_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
 issue(number:$n){state projectItems(first:20){nodes{id project{id}
  fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}}}}}}"""


def enabled():
    return os.environ.get('SWARM_COVERED', '1').strip().lower() not in ('0', 'off', 'no', 'false', '')


class Covered(Exception):
    """An open PR may already do the issue: nothing was made. Its card goes to Needs Input
    with a question for the board owner."""


def cache_path():
    from . import paths
    return Path(os.environ.get('SWARM_COVERED_CACHE') or paths.state_dir() / 'covered.json')


def key(repo, n):
    return f"{repo}#{int(n)}"


@contextlib.contextmanager
def _locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{path}.lock", 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _read(path):
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    for part in ('repos', 'noted', 'asked'):
        if not isinstance(d.get(part), dict):
            d[part] = {}
    return d


def _write(path, d):
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, path)


def links(prs, repo):
    """{'closes': {issue key: [PR key]}, 'shared': the same for only the PRs that close two or more
    issues (tangentswarm #988)} from the open PRs of repo (GraphQL nodes of _PRS): the issues
    each PR closes, same repo or cross-repo."""
    closes, shared = {}, {}
    for p in prs or []:
        pr = key(repo, p['number'])
        mine = {key((i.get('repository') or {}).get('nameWithOwner') or repo, i['number'])
                for i in ((p.get('closingIssuesReferences') or {}).get('nodes')) or []}
        for k in sorted(mine):
            for d in (closes, shared) if len(mine) > 1 else (closes,):
                if pr not in d.setdefault(k, []):
                    d[k].append(pr)
    return {'closes': closes, 'shared': shared}


# -- the read --------------------------------------------------------------------------------------

def _gh(argv):
    from . import tick
    return (tick.sh(argv, check=True).stdout or '').strip()


def fetch(repo, sh=None, prs=(), cursor=None):
    """The open PR nodes of repo, read now. Raises on any error: the outcome is unknown.
    prs, cursor: the pages that the caller already has, and where the next page starts."""
    from . import ghretry
    sh = sh or _gh
    owner, name = repo.split('/', 1)
    prs = list(prs)
    while True:
        argv = ['gh', 'api', 'graphql', '-f', f'query={PRS_Q}', '-f', f'owner={owner}', '-f', f'name={name}']
        argv += ['-f', f'c={cursor}'] if cursor else []
        d = json.loads(ghretry.retry(lambda: sh(argv), backoff=()))
        if d.get('errors') and not d.get('data'):
            raise RuntimeError(f"GraphQL: {str(d['errors'])[:200]}")
        r = (d.get('data') or {}).get('repository')
        if not isinstance(r, dict) or not isinstance(r.get('pullRequests'), dict):
            raise RuntimeError(f"no open PR list in the answer for {repo}")
        prs += r['pullRequests'].get('nodes') or []
        page = r['pullRequests'].get('pageInfo') or {}
        if not page.get('hasNextPage'):
            return prs
        cursor = page['endCursor']


def fetch_many(repos, sh=None):
    """{repo: its open PR nodes} of repos, read now with ONE aliased query (tangentswarm #957).
    The next pages of a repo with more PRs are read alone. Raises on any error."""
    from . import ghretry
    sh = sh or _gh
    parts = []
    for i, repo in enumerate(repos):
        owner, name = repo.split('/', 1)
        parts.append(f'r{i}: repository(owner:{json.dumps(owner)},name:{json.dumps(name)}){{{_FIRST}}}')
    argv = ['gh', 'api', 'graphql', '-f', f"query=query{{{' '.join(parts)}}}"]
    data = json.loads(ghretry.retry(lambda: sh(argv), backoff=())).get('data') or {}
    out = {}
    for i, repo in enumerate(repos):
        got = (data.get(f'r{i}') or {}).get('pullRequests')
        if not isinstance(got, dict):
            raise RuntimeError(f"no open PR list in the answer for {repo}")
        page = got.get('pageInfo') or {}
        out[repo] = got.get('nodes') or []
        if page.get('hasNextPage'):
            out[repo] = fetch(repo, sh, out[repo], page['endCursor'])
    return out


def _young(rec, max_age, now):
    # a record with no 'shared' is from before tangentswarm #988: it is read again
    return (bool(rec) and all(isinstance(rec.get(x), dict) for x in ('closes', 'shared'))
            and now - float(rec.get('at') or 0) < max_age)


def _keep(recs, path):
    """Cache recs ({repo: record}) under the lock; never an older read over a newer one."""
    with _locked(path):
        d = _read(path)
        new = {r: rec for r, rec in recs.items() if float((d['repos'].get(r) or {}).get('at') or 0) <= rec['at']}
        if new:
            d['repos'].update(new)
            _write(path, d)


def read_many(repos, sh=None, max_age=TTL, path=None, now=None):
    """{repo: its repo_links record, or the error of its read} (tangentswarm #957). The repos
    with no young record in the cache are read with one query for each BATCH of them. When that
    query fails, each of its repos is read alone, so one bad repo never hides the others. A
    rate limit ends the reads: it is the answer of every repo that is not read yet."""
    from . import gqlmeter
    path = Path(path) if path else cache_path()
    now = time.time() if now is None else now
    out = {}
    if max_age > 0:
        with _locked(path):
            kept = _read(path)['repos']
        out = {r: kept[r] for r in repos if _young(kept.get(r), max_age, now)}
    miss = [r for r in repos if r not in out]

    def limited(e):
        return isinstance(e, gqlmeter.RateLimited) or gqlmeter.is_rate_limit(str(e))
    for i in range(0, len(miss), BATCH):
        chunk = miss[i:i + BATCH]
        if len(chunk) > 1:
            try:
                got = {r: dict(links(prs, r), at=now) for r, prs in fetch_many(chunk, sh).items()}
            except Exception as e:
                if limited(e):
                    out.update({r: e for r in miss[i:]})
                    return out
            else:
                _keep(got, path)
                out.update(got)
                continue
        for r in chunk:
            try:
                out[r] = repo_links(r, sh=sh, max_age=0, path=path, now=now)
            except Exception as e:
                out[r] = e
                if limited(e):
                    out.update({x: e for x in miss if x not in out})
                    return out
    return out


def repo_links(repo, sh=None, max_age=TTL, path=None, now=None):
    """links() of repo's open PRs. From the cache when it is younger than max_age. A fresh
    read is cached under the lock (keyed by owner/repo). A failed read raises and caches
    nothing."""
    path = Path(path) if path else cache_path()
    now = time.time() if now is None else now
    if max_age > 0:
        with _locked(path):
            rec = _read(path)['repos'].get(repo)
        if _young(rec, max_age, now):
            return rec
    rec = dict(links(fetch(repo, sh=sh), repo), at=now)
    _keep({repo: rec}, path)
    return rec


def _scan(repo):
    """The repos whose open PRs can cover an issue of repo: every swarm repo, and repo."""
    from . import board
    return tuple(dict.fromkeys((repo,) + tuple(board.all_repos())))


def text(found):
    """The links as one line."""
    return '; '.join(f"open PR {l['pr']} closes this issue" for l in found)


def prs_of(found):
    return sorted({l['pr'] for l in found})


def find(repo, n, sh=None, max_age=TTL, path=None, now=None, scan=None, memo=None):
    """The links [{pr}] of the open PRs in other repos that close repo#n. [] when it may
    start: no such PR, or an open PR in repo closes it (its own PR). Raises when a read
    fails and nothing that was read lets the issue start.
    memo: {repo: record or error} of one pass, so a repo is read once in it."""
    from . import gqlmeter
    k, found, failed = key(repo, n), [], None
    memo = {} if memo is None else memo
    # Codex on PR #522: the issue's own repo is read first; its own PR ends the scan at once, so a
    # failed read of another repo does not hold an issue that has its own PR.
    order = list(dict.fromkeys((repo,) + tuple(scan or _scan(repo))))
    for r in order:
        if r not in memo:  # tangentswarm #957: the own repo alone, then all the others at once
            want = [r] if r == repo else [x for x in order if x not in memo]
            memo.update(read_many(want, sh=sh, max_age=max_age, path=path, now=now))
        if isinstance(memo[r], Exception):
            failed = failed or memo[r]
            if r == repo:
                break  # its own PR is not known: no later read can let it start
            if isinstance(memo[r], gqlmeter.RateLimited) or gqlmeter.is_rate_limit(str(memo[r])):
                break  # the quota is out: no other read can succeed now
            continue
        by = memo[r]['closes'].get(k) or []
        if r == repo and by:
            return []
        found += [{'pr': pr} for pr in by if {'pr': pr} not in found]
    if failed is not None:
        raise failed
    return found


def why_covered(repo, n, own_ok=False, **kw):
    """('', []) when repo#n may start; else (why not, its links). A failed read is a reason
    with no links, and so is a PR of repo that closes n together with other issues
    (tangentswarm #988: n is taken; own_ok lets a run again of that PR's own launch pass).
    Raises gqlmeter.RateLimited: the quota is out, so no read can succeed now."""
    if not enabled():
        return '', []
    from . import gqlmeter
    kw.pop('labels', None)  # no label is read any more (#651: no override label)
    if kw.get('memo') is None:
        kw['memo'] = {}
    try:
        found = find(repo, n, **kw)
    except gqlmeter.RateLimited:
        raise
    except Exception as e:
        if gqlmeter.is_rate_limit(str(e)):
            raise gqlmeter.RateLimited(str(e)[:200]) from e
        return f"the open PRs could not be read ({type(e).__name__}: {str(e)[:120]})", []
    by = [] if own_ok or found else kw['memo'][repo]['shared'].get(key(repo, n))
    if by:
        return f"open PR {', '.join(by)} closes it together with other issues: it is taken", []
    return (f"it may already have a PR: {text(found)}", found) if found else ('', [])


# -- the question for the board owner ---------------------------------------------------------------

def _release_cols():
    from . import board
    return (board.BACKLOG, board.ACTIVE)


RELEASE_COLS = _release_cols()  # the answer that starts it: the owner moved the card here


def released(repo, n, found, path=None):
    """True when the board owner was asked about every PR in found (the card went to Needs
    Input with the question). The owner's answer is the card that leaves Needs Input."""
    path = Path(path) if path else cache_path()
    with _locked(path):
        rec = _read(path)['asked'].get(key(repo, n)) or {}
    return bool(found) and set(prs_of(found)) <= set(rec.get('prs') or ())


def question(found):
    from .stophook import QUESTION_MARK
    prs = prs_of(found)
    one = len(prs) == 1
    return (f"{QUESTION_MARK}\n{MARK}\n**Question** (the card is in Needs Input; the swarm, mechanical).\n\n"
            f"The swarm did not start a worker on this issue. An open PR in another repo may already do it: "
            f"{text(found)}.\n\n"
            f"- If {'that PR does' if one else 'one of those PRs does'} this issue, leave the card here "
            "or move it to Blocked; the PR closes the issue when it merges.\n"
            "- If not, answer here and move the card to Backlog. The swarm then starts a worker on it, "
            f"and asks again only when another open PR closes this issue.")


def _column(b, value):
    from . import board
    value = value or {}
    if b is not None and b is not board.DEFAULT:
        by_id = {v: k for k, v in b.option.items()}
        return by_id.get(value.get('optionId')) or board.by_name(value.get('name'))
    return board.column(value)


def card(repo, n, sh=None):
    """(state, item id, column) of issue repo#n on its repo's board, read now; item is None
    when it has no card. Raises when the read fails."""
    from . import board, boards
    sh = sh or _gh
    b = board.for_repo(repo)
    owner, name = repo.split('/', 1)

    def gql(q, /, **v):
        argv = ['gh', 'api', 'graphql', '-f', f'query={q}']
        for k_, val in v.items():
            if val is not None:
                argv += ['-F', f'{k_}={val}']
        d = json.loads(sh(argv) or '{}')
        if d.get('errors') and not d.get('data'):
            raise RuntimeError(f"GraphQL: {str(d['errors'])[:200]}")
        return d.get('data') or {}
    node = (gql(CARD_Q, owner=owner, name=name, n=int(n)).get('repository') or {}).get('issue') or {}
    for it in (node.get('projectItems') or {}).get('nodes') or []:
        if b is not None and (it.get('project') or {}).get('id') == b.id:
            return node.get('state'), it['id'], _column(b, it.get('fieldValueByName'))
    if b is not None and boards.cross_owner(b, repo):  # tangentswarm #544
        return (node.get('state'), *boards.content_item(gql, b, repo, n))
    return node.get('state'), None, None


def _move(repo, n, item, sh):
    from . import board
    b = board.for_repo(repo)
    g = {'project_id': lambda: b.id, 'STATUS_FIELD': b.status_field}  # Project 4 without hr-gate's g
    board.move_card(g, item, board.NEEDS_INPUT, sh, n=int(n), b=b, repo=repo, kind='issue', frm=board.BACKLOG)


def ask(repo, n, found, sh=None, path=None, now=None):
    """Ask the board owner about repo#n: the question on the issue, then its card Backlog ->
    Needs Input. Once for each set of PRs. The column is read again right before the move: a
    card that left Backlog (a person moved it) is not moved. The question is recorded once it
    is posted (no second comment), and the ask only once the card is in Needs Input; the
    read, the post, the move and the records are under one lock, so two pickers do not both
    ask. Returns a line that says what happened. Raises when a step fails: what is not
    recorded is tried again on the next pass."""
    from . import board, ghretry
    sh = sh or _gh
    path = Path(path) if path else cache_path()
    now = time.time() if now is None else now
    prs, k = prs_of(found), key(repo, n)
    with _locked(path):
        if set(prs) <= set((_read(path)['asked'].get(k) or {}).get('prs') or ()):
            return 'asked before'
        state, item, col = card(repo, n, sh)
        if state and state != 'OPEN':
            return f"the issue is {state.lower()}: no question"
        if not item:
            return f"it has no card on its board: no question, it waits in {board.BACKLOG}"
        if col not in (board.BACKLOG, board.NEEDS_INPUT):
            return f"its card is in {col or 'no column'} now: no question"
        if (_read(path)['noted'].get(k) or {}).get('prs') != prs:
            ghretry.comment(sh, repo, int(n), question(found), backoff=())
            d = _read(path)
            d['noted'][k] = {'prs': prs, 'at': now}
            _write(path, d)
        if col != board.NEEDS_INPUT:
            # Codex on PR #652: the post takes time, and a person may move the card meanwhile;
            # move_card checks the source column only before a retry, so read it again here
            state, item, col = card(repo, n, sh)
            if (state and state != 'OPEN') or not item or col not in (board.BACKLOG, board.NEEDS_INPUT):
                return (f"the question is posted, but the card is in {col or 'no column'} now "
                        "(moved while it was posted): not moved")
            if col != board.NEEDS_INPUT:
                _move(repo, n, item, sh)
        d = _read(path)
        d['asked'][k] = {'prs': prs, 'at': now}
        _write(path, d)
    return f"asked the board owner; the card is in {board.NEEDS_INPUT}"


# -- the checks -----------------------------------------------------------------------------------

def check(repo, n, sh=None, path=None, scan=None, own_ok=False):
    """The launch-time check: a fresh read of the open PRs. Raises Covered when repo#n may
    not launch; a doubt not yet asked is asked (the card goes to Needs Input). own_ok: as in
    why_covered."""
    from . import board, gqlmeter
    try:
        why, found = why_covered(repo, n, sh=sh, max_age=0, path=path, scan=scan, own_ok=own_ok)
    except gqlmeter.RateLimited as e:
        why, found = f"the open PRs could not be read ({str(e)[:120]})", []
    if not why:
        return
    if found and released(repo, n, found, path):
        try:  # class 1: the answer is the card out of Needs Input; read it now
            _, _, col = card(repo, n, sh)
        except Exception as e:
            raise Covered(f"{key(repo, n)}: {why}; its card could not be read "
                          f"({type(e).__name__}: {str(e)[:120]})") from e
        if col in RELEASE_COLS:  # Codex on PR #652: an answer that says start, never Blocked or no card
            return
        raise Covered(f"{key(repo, n)}: {why}; its card is in {col or 'no column'}, not in "
                      f"{' or '.join(RELEASE_COLS)}: no start")
    said = ''
    if found:
        try:
            said = f"; {ask(repo, n, found, sh=sh, path=path)}"
        except Exception as e:
            said = f"; the question was not asked ({type(e).__name__}: {str(e)[:80]})"
    raise Covered(f"{key(repo, n)}: {why}{said}")


def uncovered(issues, repo_of, sh=None, path=None, now=None, out=None, tell=True, scan=None):
    """The issues (in order) that may start, read through the cache: one read per repo in a
    pass. A covered issue is left out, and its card goes to Needs Input with the question
    (tell False: a dry run, nothing is asked). An issue whose question was answered (its
    card is back in Backlog, so a picker sees it) starts. A rate limit stops the scan: the
    rest wait for the next pass. repo_of(issue) -> 'owner/repo'. out(line): one line per
    issue left out or released."""
    from . import gqlmeter
    keep, memo = [], {}
    for at, i in enumerate(issues):
        repo, n = repo_of(i), i['number']
        try:
            why, found = why_covered(repo, n, sh=sh, path=path, now=now, scan=scan, memo=memo)
        except gqlmeter.RateLimited as e:
            if out:
                out(f"pick: open PRs not read ({str(e)[:120]}): {len(issues) - at} issue(s) wait for the next pass")
            break
        if not why:
            keep.append(i)
            continue
        if found and released(repo, n, found, path):
            keep.append(i)
            if out:
                out(f"pick: {key(repo, n)} starts: {why}; the board owner answered the question")
            continue
        said = ''
        if tell and found:
            try:
                said = f"; {ask(repo, n, found, sh=sh, path=path, now=now)}"
            except Exception as e:  # the question only: the pick goes on, and the next pass tries again
                said = f"; the question was not asked ({type(e).__name__}: {str(e)[:80]})"
        if out:
            out(f"pick: {key(repo, n)} skipped: {why}{said}")
    return keep
