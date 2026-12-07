"""The `blocked` label: a bot holds the merge of a PR on purpose (tangentswarm #245).

The hold has two parts, always together:
  - the `blocked` label on the PR or issue (the board card shows it);
  - a comment that names the blocker and the reason, with one machine-readable line per
    blocker:  `Blocked by: owner/repo#N`

The merge gates skip a `blocked` item: swarm-ready-merge and the Project 6 MERGE-READY merge
(p6merge) refuse it, and the flow (Flow.columns: the hr-gate pull to Staging) leaves it out,
as it does a parked PR.

This module is plain code, no AI step:

    swarm-blocked hold OWNER/REPO N --by owner/repo#M [--by ...] --reason "WHY"
    swarm-blocked check OWNER/REPO N          lift the hold of one item if its blockers closed
    swarm-blocked sweep [--blocker owner/repo#M]   the same for every open `blocked` item
    swarm-blocked labels                      create or update the label on every swarm repo

The lift, when every named blocker is closed or merged: one comment that the hold is lifted,
then the label comes off, then the board owner bot is woken to final-check and merge (the
owner bot of the item's board, else swarmbot/minbot through the exception wake). swarm-promoted
runs the sweep at once when swarm-webhook pokes it (a close or merge in a swarm repo), and
every SWEEP_EVERY s, so a missed event or a blocker in another repo is caught too.

The latest comment with a `Blocked by:` line names the current blockers. The lift is safe to
run again: a lift comment already posted after the latest hold comment is not posted twice,
and the label removal and the wake are tried again on the next pass until they are done.
"""
import argparse
import os
import re
import sys
import time
from pathlib import Path

LABEL = 'blocked'
COLOR = 'B60205'
DESCRIPTION = 'A bot holds the merge on purpose. See the "Blocked by:" comment for the blocker and the reason.'
HOLD_MARK = '<!-- swarm-blocked-label -->'
LIFT_MARK = '<!-- swarm-blocked-lifted -->'
BLOCKED_BY_RE = re.compile(r'^[ \t>*_`-]*Blocked by:[ \t]*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)\b', re.M | re.I)
REF_RE = re.compile(r'^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)$')
SWEEP_EVERY = 300  # s between the daemon's sweeps

ITEM_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
 issueOrPullRequest(number:$n){__typename
  ...on Issue{state labels(first:50){nodes{name}} comments(last:100){nodes{id body createdAt}}}
  ...on PullRequest{state headRefOid labels(first:50){nodes{name}} comments(last:100){nodes{id body createdAt}}}}}}"""

SEARCH_Q = """query($q:String!){search(query:$q,type:ISSUE,first:100){nodes{
 ...on Issue{number repository{nameWithOwner} comments(last:100){nodes{body}}}
 ...on PullRequest{number repository{nameWithOwner} comments(last:100){nodes{body}}}}}}"""


class HoldError(ValueError):
    pass


# -- pure helpers -----------------------------------------------------------------------------

def is_blocked(labels):
    """True when one of the label names is `blocked` (case ignored)."""
    return any((x or '').strip().lower() == LABEL for x in labels or ())


def parse_ref(ref):
    """'owner/repo#N' -> ('owner/repo', N), else HoldError."""
    m = REF_RE.match((ref or '').strip())
    if not m:
        raise HoldError(f"a blocker is owner/repo#N, not {ref!r}")
    return m.group(1), int(m.group(2))


def blockers_in(body):
    """[(repo, n)] of the `Blocked by:` lines of body, in order, without repeats."""
    out = []
    for m in BLOCKED_BY_RE.finditer(body or ''):
        ref = (m.group(1), int(m.group(2)))
        if ref not in out:
            out.append(ref)
    return out


def ref(r):
    return f"{r[0]}#{r[1]}"


def hold_body(blockers, reason):
    lines = [HOLD_MARK, f"Merge held: this item has the `{LABEL}` label. A bot holds the merge until "
                        f"{'the blocker closes' if len(blockers) == 1 else 'every blocker closes'}.", '',
             f"Reason: {reason.strip()}", '']
    lines += [f"Blocked by: {ref(b)}" for b in blockers]
    lines += ['', 'The swarm lifts the hold when the blocker closes or merges.']
    return '\n'.join(lines)


def lift_body(blockers, states):
    said = ', '.join(f"{ref(b)} is {states[b].lower()}" for b in blockers)
    return (f"{LIFT_MARK}\nHold lifted: {said}. The `{LABEL}` label is removed, and the board owner bot "
            "is woken to final-check and merge.")


def hold_state(comments):
    """(blockers, hold comment, lifted) from the item's comments, oldest first. blockers: those
    of the latest comment with a `Blocked by:` line ([] if none). lifted: a lift comment came
    after that hold comment."""
    hold, at, lifted = [], None, False
    for c in comments or ():
        body = c.get('body') or ''
        found = blockers_in(body)
        if found and LIFT_MARK not in body:
            hold, at, lifted = found, c, False
        elif LIFT_MARK in body and at is not None:
            lifted = True
    return hold, at, lifted


def _names(node):
    return [x.get('name') for x in ((node or {}).get('labels') or {}).get('nodes') or []]


def _comments(node):
    return ((node or {}).get('comments') or {}).get('nodes') or []


# -- the side effects -------------------------------------------------------------------------

def _gql():
    from . import hookgate
    return hookgate.gql


def _sh(argv):
    from . import tick
    return tick.sh(argv, check=True).stdout


def read_item(gql, repo, n):
    owner, name = repo.split('/')
    d = gql(ITEM_Q, owner=owner, name=name, n=int(n))
    return ((d or {}).get('repository') or {}).get('issueOrPullRequest') or {}


def ensure_label(repo, sh=None):
    """Create the label on repo, or update its color and description (gh --force)."""
    (sh or _sh)(['gh', 'label', 'create', LABEL, '-R', repo, '--color', COLOR,
                 '--description', DESCRIPTION, '--force'])


def hold(repo, n, blockers, reason, gql=None, sh=None, dry=False):
    """Put the hold on repo#n: the label exists, the comment with the blockers goes first (so
    the label never stands without its reason), then the label. A fresh read confirms it.
    Returns a note line; raises HoldError when the input is wrong or the label did not stick."""
    gql, sh = gql or _gql(), sh or _sh
    blockers = [parse_ref(b) if isinstance(b, str) else (b[0], int(b[1])) for b in blockers or ()]
    if not blockers:
        raise HoldError('name at least one blocker (owner/repo#N)')
    if not (reason or '').strip():
        raise HoldError('give the reason in one or two sentences')
    if (repo, int(n)) in blockers:
        raise HoldError(f"{repo}#{n} cannot block itself")
    item = read_item(gql, repo, n)
    if not item:
        raise HoldError(f"{repo}#{n} could not be read")
    if item.get('state') != 'OPEN':
        raise HoldError(f"{repo}#{n} is {(item.get('state') or '?').lower()}: no hold")
    body = hold_body(blockers, reason)
    if dry:
        return f"would hold {repo}#{n}: blocked by {', '.join(ref(b) for b in blockers)}"
    from . import alerts
    with alerts.once_lock(_lock_key(repo, n)):  # never between a check's reads and its lift (Codex on PR #302)
        return _hold(repo, n, blockers, reason, body, gql, sh)


def _lock_key(repo, n):
    return f"blocked-check:{repo}#{int(n)}"


def _hold(repo, n, blockers, reason, body, gql, sh):
    ensure_label(repo, sh)
    sh(['gh', 'api', '-X', 'POST', f'repos/{repo}/issues/{int(n)}/comments', '-f', f'body={body}'])
    sh(['gh', 'api', '-X', 'POST', f'repos/{repo}/issues/{int(n)}/labels', '-f', f'labels[]={LABEL}'])
    if not is_blocked(_names(read_item(gql, repo, n))):
        raise HoldError(f"{repo}#{n}: the hold comment is posted, but the label is not on it")
    _log('hold', repo, n, [f"blocked by {', '.join(ref(b) for b in blockers)}: {reason.strip()[:200]}"])
    return f"{repo}#{n} held: blocked by {', '.join(ref(b) for b in blockers)}"


def blocker_states(gql, blockers):
    """{blocker: 'OPEN' | 'CLOSED' | 'MERGED' | None (not readable)}."""
    out = {}
    for b in blockers:
        try:
            out[b] = (read_item(gql, b[0], b[1]) or {}).get('state') or None
        except Exception:
            out[b] = None
    return out


def check(repo, n, gql=None, sh=None, wake=None, dry=False):
    """Lift the hold of repo#n when every blocker of its latest hold comment is closed or merged.
    Every step reads fresh state first. Returns {'state', 'why'}: state is lifted, held,
    no-hold or error."""
    from . import alerts
    with alerts.once_lock(_lock_key(repo, n)):  # the webhook, the daemon and hold(): one at a time
        return _check(repo, n, gql or _gql(), sh or _sh, wake, dry)


def _check(repo, n, gql, sh, wake, dry):
    what = f"{repo}#{n}"
    item = read_item(gql, repo, n)
    if not item:
        return _res('error', f"{what} could not be read")
    if item.get('state') != 'OPEN':
        return _res('no-hold', f"{what} is {(item.get('state') or '?').lower()}")
    labeled = is_blocked(_names(item))
    blockers, at, lifted = hold_state(_comments(item))
    if not labeled:
        return _res('no-hold', f"{what} has no {LABEL} label")
    if not blockers:
        return _res('held', f"{what} has the {LABEL} label but no `Blocked by: owner/repo#N` comment: left as is")
    states = blocker_states(gql, blockers)
    open_ = [ref(b) + (' (not readable)' if states[b] is None else '') for b in blockers
             if states[b] not in ('CLOSED', 'MERGED')]
    if open_:
        return _res('held', f"{what} stays held: {', '.join(open_)} not closed")
    if dry:
        return _res('lifted', f"would lift the hold of {what}: {', '.join(ref(b) for b in blockers)} closed")
    hold_id = _hold_id(at)
    changed = f"{what}: the hold changed during the check; the next pass checks it again"
    # Codex on PR #302: a person or bot may post a new hold (an open blocker) while the blockers
    # are read. Each step below reads the item again and goes on only for the same hold.
    now = read_item(gql, repo, n)
    if _current(now) != (hold_id, blockers):
        return _res('held', changed)
    if not hold_state(_comments(now))[2]:
        sh(['gh', 'api', '-X', 'POST', f'repos/{repo}/issues/{int(n)}/comments', '-f',
            f'body={lift_body(blockers, states)}'])
        now = read_item(gql, repo, n)
        if _current(now) != (hold_id, blockers):
            return _res('held', changed)
    key = f"blocked-lift:{repo}#{int(n)}:{hold_id}"
    # Codex on PR #302: the wake is kept on disk before the label goes, so a failure after the
    # removal cannot lose it (the label-free item is not found by the next search)
    keep_wake(repo, int(n), blockers, item.get('headRefOid'), key)
    if is_blocked(_names(now)):
        try:
            sh(['gh', 'api', '-X', 'DELETE', f'repos/{repo}/issues/{int(n)}/labels/{LABEL}'])
        except Exception as e:
            if is_blocked(_names(read_item(gql, repo, n))):
                return _res('error', f"{what}: the label removal failed ({type(e).__name__}: {str(e)[:120]}); "
                                     "the next pass tries again")
    now = read_item(gql, repo, n)
    if _current(now) != (hold_id, blockers):  # a new hold came in just before the removal: put it back
        drop_wake(key)
        if not is_blocked(_names(now)):
            sh(['gh', 'api', '-X', 'POST', f'repos/{repo}/issues/{int(n)}/labels', '-f', f'labels[]={LABEL}'])
        return _res('held', changed)
    if is_blocked(_names(now)):
        return _res('error', f"{what}: the {LABEL} label is still on it; the next pass tries again")
    note = send_wake(key, wake)
    _log('lift', repo, n, [f"{', '.join(ref(b) for b in blockers)} closed", note])
    return _res('lifted', f"{what}: hold lifted ({', '.join(ref(b) for b in blockers)} closed); {note}")


def _hold_id(at):
    return (at or {}).get('id') or (at or {}).get('createdAt') or ''


def _current(item):
    """(hold comment id, blockers) of the latest hold of the item as read now."""
    blockers, at, _ = hold_state(_comments(item))
    return _hold_id(at), blockers


# -- the kept wakes: on disk from before the label removal until the wake is sent ---------------

def wake_dir():
    from . import alerts
    return Path(alerts.STATE).with_name('blocked-wakes')  # read at call time: tests move STATE


def _wake_path(key):
    import hashlib
    return wake_dir() / (hashlib.sha1(key.encode()).hexdigest()[:20] + '.json')


def keep_wake(repo, n, blockers, head, key):
    """Write the wake (atomic: temp file and rename) before the label is removed."""
    import json
    path = _wake_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps({'repo': repo, 'n': int(n), 'blockers': [ref(b) for b in blockers],
                               'head': head, 'key': key}))
    os.replace(tmp, path)


def drop_wake(key):
    _wake_path(key).unlink(missing_ok=True)


def send_wake(key, wake=None):
    """Send the kept wake of key; it leaves the disk only when the wake returned (sent, or kept
    by the exception wake). An error leaves it for retry_wakes."""
    import json
    path = _wake_path(key)
    x = json.loads(path.read_text())
    note = (wake or wake_owner)(x['repo'], int(x['n']), [parse_ref(b) for b in x['blockers']], x.get('head'), key)
    drop_wake(key)
    return note


def retry_wakes(gql=None, wake=None, dry=False):
    """Send each kept wake again (the sweep runs this first). Each one runs under the item's
    lock (the same as check() and hold()) and on a fresh read (Codex on PR #302):
      - the item is closed: the wake is dropped;
      - the latest hold is not the one the wake was kept for (a new hold, even one whose label
        is not on yet): the wake is dropped; the new hold gets its own wake when it lifts;
      - the item has the label of that same hold (the removal failed): it stays kept, and
        check() finishes it;
      - else the wake is sent.
    dry: only say what it would do; nothing is sent or dropped. Returns the notes."""
    import json
    from . import alerts
    d, out = wake_dir(), []
    for path in sorted(d.glob('*.json')) if d.is_dir() else []:
        try:
            x = json.loads(path.read_text())
            repo, n, key = x['repo'], int(x['n']), x['key']
        except (OSError, ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)
            continue
        try:
            with alerts.once_lock(_lock_key(repo, n)):
                out += _retry_wake(gql or _gql(), repo, n, key, wake, dry)
        except Exception as e:
            out.append(f"{repo}#{n}: kept wake failed: {type(e).__name__}: {str(e)[:120]}")
    return out


def _retry_wake(gql, repo, n, key, wake, dry):
    item = read_item(gql, repo, n)
    would = 'would be ' if dry else 'is '
    if not item or item.get('state') != 'OPEN':
        if not dry:
            drop_wake(key)
        return [f"{repo}#{n}: closed; its kept wake {would}dropped"]
    if _current(item)[0] != key.rsplit(':', 1)[-1]:
        if not dry:
            drop_wake(key)
        return [f"{repo}#{n}: held again by a new hold; the old kept wake {would}dropped"]
    if is_blocked(_names(item)):
        return []
    return [f"{repo}#{n}: kept wake: " + ('would be sent' if dry else send_wake(key, wake))]


def wake_owner(repo, n, blockers, head, key, post=None, fallback=None):
    """Wake the bot that final-checks and merges repo#n, once per key (the hold comment).
    The board's owner bot (alerts.owner_bot); with none, or when its POST fails, swarmbot
    through the exception wake (webhook.wake_exception keeps it and sends it again)."""
    from . import alerts, webhook
    st = alerts.state()
    why = (f"{repo}#{n}: hold lifted ({', '.join(ref(b) for b in blockers)} closed): "
           "final-check and merge it")
    with alerts.once_lock(key):
        if alerts.done_now(st, key):
            return 'the bot was woken before'
        bot = alerts.owner_bot(repo)
        ok = False
        if bot:
            payload = {'event': 'unblocked', 'source': 'swarm', 'repo': repo, 'pr': int(n), 'head': head,
                       'blockers': [ref(b) for b in blockers], 'at': alerts.et_stamp(time.time())}
            try:
                ok = (post or (lambda x: alerts.bot_post(x, bot)))(payload) is not False
            except Exception:
                ok = False
        if ok:
            note = f"woke {bot['name']}"
        else:
            note = (fallback or (lambda: webhook.wake_exception(n, why, key=key, source='swarm-blocked')))()
        st.mark(key)
    return note


def sweep(gql=None, sh=None, repos=None, blocker=None, wake=None, dry=False, out=None):
    """check() every open `blocked` item of the swarm repos. blocker ('owner/repo#N'): only the
    items whose comments name it. Returns [{'repo', 'n', 'state', 'why'}]. One failed item
    never stops the rest."""
    from . import board
    gql = gql or _gql()
    repos = list(repos if repos is not None else board.all_repos())
    want = parse_ref(blocker) if blocker else None
    results = []
    for line in retry_wakes(gql=gql, wake=wake, dry=dry):  # Codex on PR #302: a wake lost after a removal
        if out:
            out(line)
    if not repos:
        return results
    q = f"is:open label:{LABEL} " + ' '.join(f"repo:{r}" for r in repos)
    d = gql(SEARCH_Q, q=q)
    for node in ((d or {}).get('search') or {}).get('nodes') or []:
        repo, n = (node.get('repository') or {}).get('nameWithOwner'), node.get('number')
        if not repo or not n or repo not in repos:
            continue
        if want and want not in [b for c in _comments(node) for b in blockers_in(c.get('body'))]:
            continue
        try:
            r = check(repo, n, gql=gql, sh=sh, wake=wake, dry=dry)
        except Exception as e:
            r = _res('error', f"{repo}#{n}: {type(e).__name__}: {str(e)[:160]}")
        r.update(repo=repo, n=n)
        results.append(r)
        if out:
            out(f"{r['state']}: {r['why']}")
    return results


def poke_path():
    from . import alerts
    return Path(alerts.STATE).with_name('blocked-poke')  # read at call time: tests move STATE


def poke():
    """A close or merge in a swarm repo (swarm-webhook): swarm-promoted sweeps at once. Never raises."""
    try:
        p = poke_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
    except OSError:
        pass


def poked_at():
    try:
        return poke_path().stat().st_mtime
    except OSError:
        return 0.0


def ensure_labels(repos=None, sh=None, dry=False, out=print):
    from . import board
    ok = True
    for repo in repos if repos is not None else board.all_repos():
        if dry:
            out(f"would create or update the {LABEL} label on {repo}")
            continue
        try:
            ensure_label(repo, sh)
            out(f"{repo}: {LABEL} label ready")
        except Exception as e:
            ok = False
            out(f"{repo}: {LABEL} label failed: {type(e).__name__}: {str(e)[:160]}")
    return ok


def _res(state, why):
    return {'state': state, 'why': why}


def _log(action, repo, n, notes):
    try:
        from . import eventdb
        eventdb.log_event('blocked', source='blocked', action=action, pr=int(n), repo=repo, notes=notes)
    except Exception:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-blocked', description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    h = sub.add_parser('hold', help='add the label and the "Blocked by:" comment')
    h.add_argument('repo')
    h.add_argument('n', type=int)
    h.add_argument('--by', action='append', required=True, metavar='OWNER/REPO#N')
    h.add_argument('--reason', required=True)
    c = sub.add_parser('check', help='lift the hold of one item if its blockers closed')
    c.add_argument('repo')
    c.add_argument('n', type=int)
    s = sub.add_parser('sweep', help='check every open blocked item of the swarm repos')
    s.add_argument('--blocker', metavar='OWNER/REPO#N')
    sub.add_parser('labels', help='create or update the label on every swarm repo')
    for p in (h, c, s, sub.choices['labels']):
        p.add_argument('--dry', action='store_true')
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'hold':
            print(hold(a.repo, a.n, a.by, a.reason, dry=a.dry))
            return 0
        if a.cmd == 'check':
            r = check(a.repo, a.n, dry=a.dry)
            print(f"{r['state']}: {r['why']}")
            return 1 if r['state'] == 'error' else 0
        if a.cmd == 'sweep':
            rs = sweep(blocker=a.blocker, dry=a.dry, out=print)
            print(f"{len(rs)} blocked item(s) checked")
            return 1 if any(r['state'] == 'error' for r in rs) else 0
        return 0 if ensure_labels(dry=a.dry) else 1
    except HoldError as e:
        print(f"swarm-blocked: {e}", file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
