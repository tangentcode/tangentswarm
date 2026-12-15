"""Per-PR GraphQL reads: batched, and shared between processes for a short time (tangentswarm #568).

After tangentswarm #560 the swarm still used about 4,800 GraphQL points an hour. More than half
were per-PR state reads: swarm-advance ran as about 6 processes a minute, and each one read
the same pull requests again with one query for each PR.

  batch    read_many() reads every PR that a run needs from one repo with ONE aliased query
           (p12: pullRequest(number:12){...} p15: ...), not one query for each PR.
  cache    the answer of each PR is kept in one file for each repo (DIR), shared by
           swarm-advance, swarm-promoted and the webhook. A reader that passes max_age takes
           the kept answer while it is younger than max_age seconds (TTL: 60 s) and no
           invalidate() came after it. max_age 0 (the default) always reads GitHub, and keeps
           the answer for the next reader.
  events   the webhook calls note_event() for each delivery at its arrival: the PRs that the
           delivery names are read again by the next reader. A delivery of a repo that names
           no PR (a push, an issue) marks the whole repo. A check or status delivery (it
           names a head) marks only the reads that hold check state (ci=True): the Codex
           read (advance.CODEX_FIELDS) holds none, so a burst of check runs does not make
           it old. TTL bounds the age of an answer when a delivery is lost.

The rule for a caller (AGENTS.md class 1): a kept answer may say "nothing to do". It must
never start an action. Before a move, a merge, a relay or a comment, read the PR again with
max_age 0 (boardflow.minbot_repo does this).

  AGENTS.md class 2  one flock (a .lock file beside the cache file) across each
                     read-change-write; the write is a temp file and a rename.
  AGENTS.md class 3  only an answer that GitHub gave is kept; a failed read keeps nothing.
  AGENTS.md class 4  the file name is the owner and the repo; the key in it is the PR number.
  AGENTS.md class 5  the file and each PR hold a generation. invalidate() adds one. A reader
                     that began its read before an invalidate does not keep its (old) answer.
                     A second or late delivery only invalidates again.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import time
from pathlib import Path

DIR = Path(os.environ.get('SWARM_PR_CACHE_DIR', str(Path.home() / '.cache' / 'swarm-prs')))
TTL = float(os.environ.get('SWARM_PR_CACHE_TTL', '60'))  # s; 0: nothing is kept, every call reads GitHub
KEEP = 600.0  # s: an older entry is dropped at the next write
BATCH = 10    # PRs in one aliased query: its points and its run time grow with each PR in it

# deliveries that name a commit, not always a PR: the cached PRs with that head are read again
SHA_EVENTS = {'check_suite': ('check_suite',), 'check_run': ('check_run',), 'workflow_run': ('workflow_run',),
              'workflow_job': ('workflow_job',), 'status': ()}
# deliveries of a repo that change no PR read (the card moves are read from the board item)
QUIET_EVENTS = ('ping', 'star', 'watch', 'fork', 'label', 'milestone', 'release', 'deployment',
                'deployment_status', 'page_build', 'member', 'team_add', 'installation', 'discussion',
                'discussion_comment')


def _time():
    return time.time()  # tests replace this clock


def path(repo):
    """The cache file of repo: its name holds the owner and the name."""
    return DIR / (re.sub(r'[^A-Za-z0-9_.-]', '_', str(repo).replace('/', '--')) + '.json')


def fkey(fields):
    """The key of a field list: two readers with other fields never share an answer."""
    return hashlib.sha1(fields.encode()).hexdigest()[:12]


@contextlib.contextmanager
def _locked(p):
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(f'{p}.lock', 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _load(p):
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        d = None
    if not isinstance(d, dict) or not isinstance(d.get('prs'), dict):
        d = {'gen': d.get('gen') if isinstance(d, dict) else 0, 'prs': {}}
    if not isinstance(d.get('gen'), int):
        d['gen'] = 0
    return d


def _write(p, d):
    tmp = p.with_name(f'{p.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d))
    os.replace(tmp, p)


def _entry(d, n):
    e = d['prs'].get(str(int(n)))
    if not isinstance(e, dict) or not isinstance(e.get('reads'), dict):
        e = {'gen': e.get('gen') if isinstance(e, dict) else 0, 'reads': {}}
    if not isinstance(e.get('gen'), int):
        e['gen'] = 0
    return e


def _prune(d, now):
    """Drop the answers older than KEEP, and the PRs with nothing left that were not marked
    for KEEP s (their generation must outlive a read that runs now)."""
    for k in list(d['prs']):
        e = _entry(d, k)
        e['reads'] = {fk: r for fk, r in e['reads'].items()
                      if isinstance(r, dict) and isinstance(r.get('at'), (int, float)) and now - r['at'] < KEEP}
        if not e['reads'] and now - float(e.get('inv') or 0) >= KEEP:
            del d['prs'][k]
        else:
            d['prs'][k] = e


def query(repo, numbers, fields):
    """One query for the PRs numbers of repo. One PR: the alias p (the query every single
    read always had). More: one alias p<number> for each."""
    owner, name = repo.split('/', 1)
    if len(numbers) == 1:
        parts = f'p: pullRequest(number:{int(numbers[0])}){{{fields}}}'
    else:
        parts = ' '.join(f'p{int(n)}: pullRequest(number:{int(n)}){{{fields}}}' for n in numbers)
    return f'query{{repository(owner:"{owner}",name:"{name}"){{{parts}}}}}'


def _limited(e):
    from . import gqlmeter
    return gqlmeter.limited(e)


def fetch(gql, repo, numbers, fields, one=None, complete=None):
    """{number: node} of the PRs numbers of repo, read now: one aliased query for each BATCH
    of them. A PR that GitHub does not have is {}. When a batch fails (not on a rate limit),
    each of its PRs is read alone, so one bad PR never hides the others; that read raises
    what it meets. one(n): the caller's own read of one PR (default: the query with alias p).
    complete(n, node): the caller's own completion of a node read here (tangentswarm #621:
    advance.fill_pages reads the older pages), before the answer is kept. A node that one(n)
    gave is the caller's already."""
    out = {}
    numbers = [int(n) for n in numbers]
    for i in range(0, len(numbers), BATCH):
        chunk = numbers[i:i + BATCH]
        got = None
        if len(chunk) > 1:
            try:
                got = ((gql(query(repo, chunk, fields)) or {}).get('repository') or {})
            except Exception as e:
                if _limited(e):
                    raise
                got = None
            if got is not None and any(f'p{n}' not in got for n in chunk):
                got = None  # not the answer of this query
        if got is not None:
            out.update({n: _complete(complete, n, got.get(f'p{n}') or {}) for n in chunk})
            continue
        for n in chunk:
            if one is not None:
                out[n] = one(n) or {}
                continue
            d = gql(query(repo, [n], fields))
            out[n] = _complete(complete, n, ((d or {}).get('repository') or {}).get('p') or {})
    return out


def _complete(complete, n, node):
    return complete(n, node) or {} if complete is not None and node else node


def _settled(node):
    """True when the answer node may be kept: GitHub has the PR, and its mergeable is not
    UNKNOWN (GitHub computes that after the read, and no delivery tells when it is done)."""
    return bool(node) and node.get('mergeable') != 'UNKNOWN'


def read_many(gql, repo, numbers, fields, max_age=0, now=None, one=None, ci=False, complete=None):
    """({number: node}, the set of numbers answered from the cache) for the PRs numbers of
    repo with the GraphQL fields `fields`. max_age > 0: a kept answer younger than max_age s
    is used; the others are read with ONE aliased query and kept. max_age 0: every PR is read
    now (and kept). A PR that GitHub does not have is {}. A failed read raises and keeps
    nothing. A cache file that cannot be read or written is never an error. one, complete: see fetch.
    ci: True when fields hold check or status state of the head (statusCheckRollup, check
    suites): then a check delivery of the head makes the answer old too."""
    now = now or _time
    numbers = list(dict.fromkeys(int(n) for n in numbers))
    if not numbers:
        return {}, set()
    if TTL <= 0:
        return fetch(gql, repo, numbers, fields, one, complete), set()
    p, fk = path(repo), fkey(fields)
    d = _load(p)
    t0 = now()
    out, hits = {}, set()
    for n in numbers:
        r = _entry(d, n)['reads'].get(fk)
        if (max_age and max_age > 0 and isinstance(r, dict) and isinstance(r.get('at'), (int, float))
                and isinstance(r.get('node'), dict) and r['node'] and 0 <= t0 - r['at'] < max_age):
            out[n] = r['node']
            hits.add(n)
    miss = [n for n in numbers if n not in hits]
    if not miss:
        return out, hits
    gens = {n: _entry(d, n)['gen'] for n in miss}
    # each node through JSON: the same types as a kept answer
    fresh = {n: json.loads(json.dumps(node)) for n, node in fetch(gql, repo, miss, fields, one, complete).items()}
    out.update(fresh)
    try:
        with _locked(p):
            cur = _load(p)
            if cur['gen'] == d['gen']:  # no event of the whole repo came during the read
                for n in miss:
                    e = _entry(cur, n)
                    old = e['reads'].get(fk) or {}
                    newer = isinstance(old.get('at'), (int, float)) and old['at'] > t0
                    if _settled(fresh.get(n)) and e['gen'] == gens[n] and not newer:
                        e['reads'][fk] = {'at': t0, 'node': fresh[n], 'ci': bool(ci)}
                        cur['prs'][str(n)] = e
                _prune(cur, now())
                _write(p, cur)
    except OSError:
        pass
    return {n: out.get(n) or {} for n in numbers}, hits


def read(gql, repo, n, fields, max_age=0, now=None, ci=False, complete=None):
    """(node, cached) of PR n of repo: read_many for one PR."""
    out, hits = read_many(gql, repo, [n], fields, max_age=max_age, now=now, ci=ci, complete=complete)
    return out.get(int(n)) or {}, int(n) in hits


def invalidate(repo, numbers=None, heads=None, now=None, ci_only=False):
    """The next reader reads again: the PRs numbers of repo, and the kept PRs whose head is in
    heads. With neither: every PR of repo. ci_only (a check or status delivery): of those PRs,
    only the reads that hold check state (ci=True) are dropped. A read that runs now does not
    keep its answer (the generation). Returns True when the file was marked; False when it
    could not be written (an answer is then at most max_age s old, and the caller's own work
    goes on)."""
    if not repo or TTL <= 0:
        return False
    p = path(repo)
    try:
        with _locked(p):
            d = _load(p)
            t = (now or _time)()
            if not numbers and not heads and not ci_only:
                d = {'gen': d['gen'] + 1, 'prs': {}}
            else:
                marked = {str(int(n)) for n in numbers or ()}
                heads = {h for h in heads or () if h}
                for k in d['prs']:
                    if heads and any((r.get('node') or {}).get('headRefOid') in heads
                                     for r in _entry(d, k)['reads'].values() if isinstance(r, dict)):
                        marked.add(k)
                for k in marked:
                    e = _entry(d, k)
                    keep = {fk: r for fk, r in e['reads'].items()
                            if ci_only and isinstance(r, dict) and not r.get('ci')}
                    d['prs'][k] = {'gen': e['gen'] + 1, 'reads': keep, 'inv': t}
                if heads or not marked:
                    # a read of a PR that has no kept answer yet may run now, and its head may
                    # be one of heads: no reader of this repo keeps an answer it began before
                    d['gen'] += 1
                _prune(d, t)
            _write(p, d)
        return True
    except (OSError, ValueError, TypeError):
        return False


def _prs(node):
    return [x.get('number') for x in (node or {}).get('pull_requests') or [] if isinstance(x, dict) and x.get('number')]


def event_target(event, p):
    """(repo, numbers, heads) of what delivery (event, p) makes old, or None when it changes
    no PR read. numbers and heads both empty: every PR of repo (a push moves the base of each
    PR; an issue's labels and comments are part of the PRs that close it). For a check or
    status delivery (SHA_EVENTS) only the reads with check state are old (note_event)."""
    repo = ((p or {}).get('repository') or {}).get('full_name')
    if not repo or event in QUIET_EVENTS:
        return None
    numbers, heads = [], []
    if event.startswith('pull_request'):
        n = (p.get('pull_request') or {}).get('number') or p.get('number')
        numbers = [n] if n else []
    elif event == 'issue_comment':
        issue = p.get('issue') or {}
        if issue.get('pull_request') is not None and issue.get('number'):
            numbers = [issue['number']]
    elif event in SHA_EVENTS:
        node = p
        for k in SHA_EVENTS[event]:
            node = (node or {}).get(k) or {}
        numbers = _prs(node) + _prs(node.get('check_suite'))
        heads = [node.get('head_sha') or node.get('sha'), (node.get('check_suite') or {}).get('head_sha')]
        heads = [h for h in heads if h]
    try:
        numbers = [int(n) for n in numbers]
    except (TypeError, ValueError):
        numbers = []
    return repo, numbers, heads


def note_event(event, p):
    """The webhook's arrival step: mark what the delivery makes old. Returns (repo, numbers,
    heads) when the cache was marked, else None. Never raises."""
    try:
        target = event_target(event, p)
        if target and invalidate(target[0], target[1], target[2], ci_only=event in SHA_EVENTS):
            return target
    except Exception:
        pass
    return None
