"""Do not start a worker on an issue that an open PR may already do (tangentswarm #517).

2026-12-13: the swarm started workers on platform #78, #79 and #80. Open PR #116 did all
three already, but its body closed only the umbrella issue #918 and named the three without
a closing keyword. The picker looked only at the issues a PR closes, so each of the three
looked like a Backlog issue without a PR.

An open PR covers an issue (owner/repo#N) through one of these links:

  sub      the PR closes an issue, and N is a sub-issue of that issue (GitHub sub-issues);
  tracked  the PR closes an issue, and the body of that issue names N;
  named    the body of the PR names N.

"sub" is a hard link. "tracked" and "named" are mentions: the swarm cannot know that the PR
does the work. For each link the issue is not started and its card stays in Backlog. When
every link is a mention, the swarm posts one comment on the issue that names the PR, so the
board owner can decide. The owner puts the label LABEL on the issue to start it anyway.

A PR that closes N itself is not a link: that PR is the issue's own PR, and the code that
existed before this module handles it (slots.taken_issues, the launchers).

A body names an issue as #N (the repo of the body), owner/repo#N, a github.com issue URL,
or "name #N" where name is the short name of a swarm repo (as in "platform #78"); a list
("platform #78, #79 and #80") keeps the repo of its first item. Text in code, in an HTML
comment, or on a line that says "blocked by", "depends on", "builds on" or "follow-up" is
not read: such a line names work that the PR does not do.

Two checks, as in blockers.py:

  pick time    the Backlog pickers (advance.Advance.signal for Project 4, p6merge.backlog_pull
               for Project 6) skip a covered issue. One GraphQL read per repo gives the open
               PRs; it is cached for TTL s (keyed by owner/repo) and made only when a slot is
               free.
  launch time  launcher.Launcher.launch and p6launch.P6Launcher.launch read again (max_age 0)
               right before anything is made, and raise Covered (nothing made; the issue
               stays in Backlog). So a PR opened or edited after the pick still holds it.

A read that fails holds the issue for that pass and is not cached: the outcome is unknown.

SWARM_COVERED=0 turns both checks off.
"""
import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path

TTL = int(os.environ.get('SWARM_COVERED_TTL', '600'))  # s a cached read is used by the pickers
LABEL = os.environ.get('SWARM_COVERED_OVERRIDE', 'start-anyway')  # on the issue: start it anyway
MARK = '<!-- swarm-covered -->'
SUB, TRACKED, NAMED = 'sub', 'tracked', 'named'
MENTIONS = (TRACKED, NAMED)

_PRS = """pullRequests(states:OPEN, first:50, after:$c){pageInfo{hasNextPage endCursor} nodes{number body
  closingIssuesReferences(first:10){nodes{number body repository{nameWithOwner}
   subIssues(first:50){nodes{number repository{nameWithOwner}}}}}}}"""
PRS_Q = "query($owner:String!,$name:String!,$c:String){repository(owner:$owner,name:$name){%s}}" % _PRS
ISSUE_Q = ("query($owner:String!,$name:String!,$n:Int!,$c:String){repository(owner:$owner,name:$name){"
           "issue(number:$n){labels(first:50){nodes{name}}} %s}}" % _PRS)


def enabled():
    return os.environ.get('SWARM_COVERED', '1').strip().lower() not in ('0', 'off', 'no', 'false', '')


class Covered(Exception):
    """An open PR may already do the issue: nothing was made, and the issue stays in Backlog."""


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
    for part in ('repos', 'noted'):
        if not isinstance(d.get(part), dict):
            d[part] = {}
    return d


def _write(path, d):
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, path)


# -- the issues a body names ---------------------------------------------------------------------

_NOT_TEXT = re.compile(r'```.*?```|~~~.*?~~~|`[^`\n]*`|<!--.*?-->', re.S)
_NOT_ITS_WORK = re.compile(r'\b(?:blocked by|depends on|builds on|follow[- ]?ups?)\b', re.I)
_REF = re.compile(r'https?://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)\b'
                  r'|(?<![\w/#&])(?:([\w.-]+/[\w.-]+)|([\w.-]+)[ \t]+)?#(\d+)\b')
_LIST_GAP = re.compile(r'^[\s,]*(?:(?:and|or|&)[\s,]*)?$', re.I)


def named(body, repo, repos=None):
    """['owner/repo#N'] of the issues that body (of a PR or issue in repo) names, in order,
    without repeats. repos: the swarm repos, for the short form "name #N"."""
    from . import board
    short = {}
    for r in (board.all_repos() if repos is None else repos):
        short.setdefault(r.split('/')[-1].lower(), r)
    out = []
    for line in _NOT_TEXT.sub(' ', body or '').splitlines():
        if _NOT_ITS_WORK.search(line):
            continue
        end, last = None, repo
        for m in _REF.finditer(line):
            if m.group(1):
                of, n, hash_at = m.group(1), m.group(2), m.start()
            else:
                n, hash_at = m.group(5), m.start(5) - 1
                word = (m.group(4) or '').lower()
                if m.group(3):
                    of = m.group(3)
                elif word in short:
                    of = short[word]
                elif end is not None and _LIST_GAP.match(line[end:hash_at]):
                    of = last  # "platform #78, #79 and #80": the repo of the first item
                else:
                    of = repo
            end, last = m.end(), of
            k = key(of, n)
            if k not in out:
                out.append(k)
    return out


def links(prs, repo, repos=None):
    """{'closes': {issue key: [PR key]}, 'links': {issue key: [{pr, how, via}]}} from the open
    PRs of repo (GraphQL nodes of _PRS)."""
    closes, found = {}, {}

    def add(k, pr, how, via):
        rec = {'pr': pr, 'how': how, 'via': via}
        if k != via and rec not in found.setdefault(k, []):
            found[k].append(rec)
    for p in prs or []:
        pr = key(repo, p['number'])
        for i in ((p.get('closingIssuesReferences') or {}).get('nodes')) or []:
            of = (i.get('repository') or {}).get('nameWithOwner') or repo
            via = key(of, i['number'])
            if pr not in closes.setdefault(via, []):
                closes[via].append(pr)
            for s in ((i.get('subIssues') or {}).get('nodes')) or []:
                add(key((s.get('repository') or {}).get('nameWithOwner') or of, s['number']), pr, SUB, via)
            for k in named(i.get('body'), of, repos):
                add(k, pr, TRACKED, via)
        for k in named(p.get('body'), repo, repos):
            add(k, pr, NAMED, None)
    return {'closes': closes, 'links': found}


# -- the read --------------------------------------------------------------------------------------

def _gh(argv):
    from . import tick
    return (tick.sh(argv, check=True).stdout or '').strip()


def fetch(repo, n=None, sh=None):
    """(open PR nodes of repo, labels of issue repo#n) read now; the labels are None without n.
    Raises on any error: the outcome is unknown."""
    from . import ghretry
    sh = sh or _gh
    owner, name = repo.split('/', 1)
    prs, labels, cursor = [], None, None
    while True:
        argv = ['gh', 'api', 'graphql', '-f', f'query={PRS_Q if n is None else ISSUE_Q}',
                '-f', f'owner={owner}', '-f', f'name={name}']
        argv += ['-F', f'n={int(n)}'] if n is not None else []
        argv += ['-f', f'c={cursor}'] if cursor else []
        d = json.loads(ghretry.retry(lambda: sh(argv), backoff=()))
        if d.get('errors') and not d.get('data'):
            raise RuntimeError(f"GraphQL: {str(d['errors'])[:200]}")
        r = (d.get('data') or {}).get('repository')
        if not isinstance(r, dict) or not isinstance(r.get('pullRequests'), dict):
            raise RuntimeError(f"no open PR list in the answer for {repo}")
        if n is not None and labels is None:
            labels = [l['name'] for l in ((r.get('issue') or {}).get('labels') or {}).get('nodes') or []]
        prs += r['pullRequests'].get('nodes') or []
        page = r['pullRequests'].get('pageInfo') or {}
        if not page.get('hasNextPage'):
            return prs, labels
        cursor = page['endCursor']


def repo_links(repo, n=None, sh=None, max_age=TTL, path=None, now=None, repos=None):
    """(links() of repo's open PRs, labels of repo#n or None). From the cache when it is
    younger than max_age and no labels are asked for. A fresh read is cached under the lock
    (keyed by owner/repo). A failed read raises and caches nothing."""
    path = Path(path) if path else cache_path()
    now = time.time() if now is None else now
    if max_age > 0 and n is None:
        with _locked(path):
            rec = _read(path)['repos'].get(repo)
        if rec and now - float(rec.get('at') or 0) < max_age:
            return rec, None
    prs, labels = fetch(repo, n=n, sh=sh)
    rec = dict(links(prs, repo, repos), at=now)
    with _locked(path):
        d = _read(path)
        if float((d['repos'].get(repo) or {}).get('at') or 0) <= now:  # never an older read over a newer one
            d['repos'][repo] = rec
            _write(path, d)
    return rec, labels


def _scan(repo):
    """The repos whose open PRs can cover an issue of repo: every swarm repo, and repo."""
    from . import board
    return tuple(dict.fromkeys((repo,) + tuple(board.all_repos())))


def text(found):
    """The links as one line."""
    out = []
    for l in found:
        if l['how'] == SUB:
            out.append(f"open PR {l['pr']} closes {l['via']}, and this issue is a sub-issue of {l['via']}")
        elif l['how'] == TRACKED:
            out.append(f"open PR {l['pr']} closes {l['via']}, and {l['via']} names this issue")
        else:
            out.append(f"the body of open PR {l['pr']} names this issue")
    return '; '.join(out)


def is_mention(found):
    """True when every link is a mention: the board owner decides."""
    return bool(found) and all(l['how'] in MENTIONS for l in found)


def find(repo, n, labels=None, sh=None, max_age=TTL, path=None, now=None, scan=None, memo=None):
    """The links [{pr, how, via}] of the open PRs that cover repo#n. [] when it may start: no
    link, an open PR closes it itself (its own PR), or it has the label LABEL. labels: the
    issue's labels when the caller has them; None reads them now. Raises when a read fails
    and nothing that was read lets the issue start.
    memo: {repo: record or error} of one pass, so a repo is read once in it."""
    labels = None if labels is None else list(labels)
    k, found = key(repo, n), []
    memo = {} if memo is None else memo

    def override():
        return LABEL.lower() in {str(l).lower() for l in labels or ()}
    if override():  # known without a read
        return []
    # Codex on PR #522: the issue's own repo is read first (it gives the labels), and a fact that
    # lets the issue start (the label, its own PR) ends the scan at once. A failed read of
    # another repo is raised only when no such fact was found, so the picker (which has the
    # labels) and the launcher (which reads them) give the same answer.
    from . import gqlmeter
    failed = None
    for r in dict.fromkeys((repo,) + tuple(scan or _scan(repo))):
        ask = int(n) if labels is None and r == repo else None
        if r not in memo or ask is not None:
            try:
                memo[r], got = repo_links(r, n=ask, sh=sh, max_age=max_age, path=path, now=now, repos=scan)
            except Exception as e:
                memo[r] = e
            else:
                labels = got if ask is not None else labels
        if isinstance(memo[r], Exception):
            failed = failed or memo[r]
            if r == repo and labels is None:
                break  # the labels are not known: no later read can let it start by the label
            if isinstance(memo[r], gqlmeter.RateLimited) or gqlmeter.is_rate_limit(str(memo[r])):
                break  # the quota is out: no other read can succeed now
            continue
        if override() or memo[r]['closes'].get(k):
            return []
        found += [l for l in memo[r]['links'].get(k) or [] if l not in found]
    if failed is not None:
        raise failed
    return found


def why_covered(repo, n, labels=None, **kw):
    """('', []) when repo#n may start; else (why not, its links). A failed read is a reason
    with no links. Raises gqlmeter.RateLimited: the quota is out, so no read can succeed now."""
    if not enabled():
        return '', []
    from . import gqlmeter
    try:
        found = find(repo, n, labels=labels, **kw)
    except gqlmeter.RateLimited:
        raise
    except Exception as e:
        if gqlmeter.is_rate_limit(str(e)):
            raise gqlmeter.RateLimited(str(e)[:200]) from e
        return f"the open PRs could not be read ({type(e).__name__}: {str(e)[:120]})", []
    return (f"it may already have a PR: {text(found)}", found) if found else ('', [])


def check(repo, n, sh=None, path=None, scan=None):
    """The launch-time check: a fresh read of the open PRs and of the issue's labels. Raises
    Covered when repo#n may not launch."""
    from . import gqlmeter
    try:
        why, _ = why_covered(repo, n, sh=sh, max_age=0, path=path, scan=scan)
    except gqlmeter.RateLimited as e:
        why = f"the open PRs could not be read ({str(e)[:120]})"
    if why:
        raise Covered(f"{key(repo, n)}: {why}")


# -- the note for the board owner ----------------------------------------------------------------

def note_body(found):
    prs = sorted({l['pr'] for l in found})
    return (f"{MARK}\nThe swarm did not start a worker on this issue. An open PR may already do it: "
            f"{text(found)}.\n\n"
            f"- If {'the PR does' if len(prs) == 1 else 'one of the PRs does'} this issue, add a closing "
            f"keyword for it to the PR body (for example `Closes #N`).\n"
            f"- If not, add the label `{LABEL}` to this issue. The swarm then starts a worker on it.")


def note(repo, n, found, sh=None, path=None, now=None):
    """Post the comment that names the PRs on repo#n, once for each set of PRs. The record is
    written only after the comment is posted, and the check, the post and the record are
    under one lock, so two pickers do not both post. True when it posted. Raises when the
    post fails: nothing is recorded, and the next pass tries again."""
    from . import ghretry
    path = Path(path) if path else cache_path()
    now = time.time() if now is None else now
    prs, k = sorted({l['pr'] for l in found}), key(repo, n)
    with _locked(path):
        if (_read(path)['noted'].get(k) or {}).get('prs') == prs:
            return False
        ghretry.comment(sh or _gh, repo, int(n), note_body(found), backoff=())
        d = _read(path)
        d['noted'][k] = {'prs': prs, 'at': now}
        _write(path, d)
    return True


def uncovered(issues, repo_of, sh=None, path=None, now=None, out=None, tell=True, scan=None):
    """The issues (in order) that no open PR covers, read through the cache: one read per repo
    in a pass. A rate limit stops the scan: the rest wait for the next pass.
    repo_of(issue) -> 'owner/repo'. out(line): one line per issue left out. tell: post the
    note for the board owner when every link is a mention (False in a dry run)."""
    from . import gqlmeter
    keep, memo = [], {}
    for at, i in enumerate(issues):
        repo, n = repo_of(i), i['number']
        try:
            why, found = why_covered(repo, n, labels=i.get('labels') or (), sh=sh, path=path, now=now,
                                     scan=scan, memo=memo)
        except gqlmeter.RateLimited as e:
            if out:
                out(f"pick: open PRs not read ({str(e)[:120]}): {len(issues) - at} issue(s) wait for the next pass")
            break
        if not why:
            keep.append(i)
            continue
        said = ''
        if tell and is_mention(found):
            try:
                said = '; the issue has a comment for the board owner' if note(
                    repo, n, found, sh=sh, path=path, now=now) else ''
            except Exception as e:  # the note only: the pick goes on, and the next pass tries again
                said = f"; the comment for the board owner was not posted ({type(e).__name__}: {str(e)[:80]})"
        if out:
            out(f"pick: {key(repo, n)} skipped: {why}{said}")
    return keep
