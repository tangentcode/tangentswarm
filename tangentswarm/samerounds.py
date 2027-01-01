"""Stop a PR that ends the same review round again and again (tangentswarm #1068).

platform #1334 went through 12 rounds in 17 hours: its worker merged main, the PR came back to Auto
Review, and the same hold or conflict came back. Nothing counted them.

A round ends when a check of Auto Review fails on a head: a hold, a red job, a failed gate row, or a
reason that sends the PR back to its worker. The rounds of a PR count together while its own change is
the same (change_id: its commits that are not merges, so a merge of main is no new change) and the
reason is the same. Each head counts once. At LIMIT such rounds hold() says stop: the caller does not
send the PR back or comment again, the card stays where it is, and one Methodology incident is opened.
The check itself still runs, so a PR whose reason goes away passes at once. A pass, or a new commit of
the PR's own, starts the count again.

The store is keyed by owner/repo#n. One lock covers each read, change and write.
"""
import fcntl
import hashlib
import json
import os
import re
import time

LIMIT = max(1, int(os.environ.get('SWARM_SAME_ROUNDS', '3')))  # identical rounds before the stop
KEEP = 30 * 86400  # s a record with no new round is kept
MANY = 20  # the newest own commits that count when GitHub lists only a part of the commits
WAITING = re.compile(r'pending|running|in progress|queued|unknown|not confirmed|timed? ?out|could not|failed to', re.I)


def path():
    from . import paths
    return paths.state_dir() / 'same-rounds.json'


def load():
    try:
        d = json.loads(path().read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _change(fn):
    """Run fn(data) under the lock and write the data back. Returns what fn returns."""
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(f'{p}.lock', 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            old = load()
            data = json.loads(json.dumps(old))
            got = fn(data)
            if data != old:
                tmp = p.with_name(f'{p.name}.{os.getpid()}.tmp')
                tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
                os.replace(tmp, p)
            return got
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def change_id(d):
    """An id of the PR's own change: its commits that are not merges (stacked.FIELDS of the read d).
    None when they are not in the read. A rebase gives new commits, so it counts as a change."""
    stack = d.get('stackCommits') or {}
    own = []
    for x in stack.get('nodes') or []:
        c = (x or {}).get('commit') or {}
        parents = c.get('parents') or {}
        if c.get('oid') and (parents.get('totalCount') or len(parents.get('nodes') or [])) < 2:
            own.append(c['oid'])
    if not own:
        return None
    if int(stack.get('totalCount') or 0) > len(stack['nodes']):
        own = own[-MANY:]  # the window moves with each merge of main; its newest own commits do not
    return hashlib.sha1(' '.join(sorted(own)).encode()).hexdigest()[:16]


def reason_key(kind, why, d):
    """The reason of a failed round without what changes from head to head (shas, counts), or None for
    a wait (a job that runs, a state that GitHub does not know yet): a wait is not the end of a round."""
    if kind in ('conflict', 'stacked'):
        return kind
    if kind in ('codex', 'threads'):
        from . import advance
        first = [((t.get('comments') or {}).get('nodes') or [{}])[0] for t in advance.head_threads(d)]
        said = sorted(f"{c.get('path')}: {(c.get('body') or '').strip().splitlines()[:1]}" for c in first)
        return 'threads ' + hashlib.sha1('\n'.join(said).encode()).hexdigest()[:12]
    from .gatechecks import CI_RUNNING
    if (why or '').startswith(CI_RUNNING) or (kind == 'gate' and WAITING.search(why or '')):
        return None
    return f"{kind.split('-')[0]}: " + re.sub(r'\b[0-9a-f]{7,40}\b', '', why or '')[:300]


def stopped(repo, n, d, kind, why):
    """True when this reason is stopped on the PR's present change and its incident is open: there is
    nothing left to do for it. Writes nothing."""
    rec = load().get(f'{repo}#{int(n)}') or {}
    r = (rec.get('reasons') or {}).get(reason_key(kind, why, d)) or {}
    return bool(r.get('told')) and rec.get('change') == change_id(d) and len(r.get('heads') or ()) >= LIMIT \
        and d.get('headRefOid') in r['heads']


def hold(repo, n, d, kind, why, dry=False, incident=None, now=time.time):
    """Count the failed round of PR repo#n on read d. None: go on as usual. At LIMIT rounds: the line
    that says the PR is stopped, after one incident (a failed one is tried again on the next pass)."""
    change, key, head = change_id(d), reason_key(kind, why, d), d.get('headRefOid')
    if not change or not key or not head:
        return None
    what = f'{repo}#{int(n)}'

    def count(data):
        for k in [k for k, r in data.items() if now() - float(r.get('at') or 0) > KEEP]:
            data.pop(k)
        rec = data.get(what)
        if not rec or rec.get('change') != change:
            rec = data[what] = {'change': change, 'reasons': {}, 'at': now()}
        r = rec['reasons'].setdefault(key, {'heads': []})
        if head not in r['heads']:
            r['heads'].append(head)
            rec['at'] = now()
        return dict(r, heads=list(r['heads']))
    r = count(load()) if dry else _change(count)
    heads = r['heads']
    if len(heads) < LIMIT:
        return None
    line = f"{len(heads)} review rounds ended the same way with no new change of its own: no new round, the card stays"
    if dry or r.get('told'):
        return line
    ask = [
        f"same-rounds:{what}:{change}:{hashlib.sha1(key.encode()).hexdigest()[:12]}",
        f"{what} repeats the same review round",
        f"{what} (https://github.com/{repo}/pull/{int(n)}) ended {len(heads)} review rounds with the same result: {why}. "
        f"Its own change is the same in all of them (heads {', '.join(h[:8] for h in heads)}; merges of main do not "
        "count). The swarm starts no new round for this reason and leaves the card where it is (tangentswarm #1068)."]

    def due(data):  # kept first, so retry() opens it when this call fails
        rec = data.get(what) or {}
        if rec.get('change') == change and key in rec.get('reasons', {}):
            rec['reasons'][key]['due'] = ask
    _change(due)
    return f"{line}; incident {_open(what, change, key, ask, incident)}"


def _open(what, change, key, ask, incident=None):
    """Open the incident ask (key, title, what). It counts as told only when it is open."""
    from . import alerts
    got = str((incident or alerts.incident)(
        *ask, fix="Find why the reason comes back and remove it. The PR goes on by itself when the check passes, and "
                  "the count starts again with a new commit of its own."))

    def tell(data):
        rec = data.get(what) or {}
        if rec.get('change') == change and key in rec.get('reasons', {}):
            rec['reasons'][key]['told'] = True
            rec['reasons'][key].pop('due', None)
    if got == 'dup' or got.startswith('http'):
        _change(tell)
    return got


def retry(incident=None):
    """Open each incident that is still due: its first try failed or was limited. Returns the results.
    swarm-promoted runs it before each full sweep of the `blocked` holds."""
    return [f"{what}: incident {_open(what, rec.get('change'), key, r['due'], incident)}"
            for what, rec in load().items() for key, r in (rec.get('reasons') or {}).items() if r.get('due')]


def clear(repo, n):
    """The check of PR repo#n passed: its count starts again."""
    what = f'{repo}#{int(n)}'
    if what in load():
        _change(lambda data: data.pop(what, None))
