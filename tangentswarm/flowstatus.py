"""flow-status: Human Review (no cap), conflict-sorted Merging, ready-next, the invariant.

    flow-status            report Human Review (each PR checked against the others), the
                           Merging (Pending) queue sorted by conflict count, the ready-next
                           candidate, In Progress, Auto Review, and whether the invariant
                           is OK or VIOLATED

tangentswarm #210 (Michal 2026-12-05): Human Review has no cap and no slot count, so its
count is never a violation (hr-gate's own invariant_status still wants exactly two; it is
not used). The invariant is invariant() below: every Human Review PR merges cleanly with
main and with every other Human Review PR.
    flow-status --fresh    ignore the report cache

A run took 75-96 s: hr-gate's fetch() built each PR from about 8 REST calls (files,
comments, reviews, check runs), and its board cache lives only 60 s, so every swarmbot
tick paid it for 10 or more PRs. The report needs none of those fields. So:

  1. ONE GraphQL query (filtered to open PRs on the server) reads the board WITH the few PR fields the report uses
     (title, head, draft, body, labels, milestones, status-change times). The PRs are put
     into hr-gate's in-process PR cache, so hr-gate's own queue and fit logic runs with no
     REST call.
  2. ONE git ls-remote reads main and every branch head (the preview tips too: <branch>-premerge,
     and any old <branch>-vN).
  3. The report is kept under a fingerprint of (board rows, the heads it depends on, the
     Merging queue file, the active fast-track). An unchanged tick prints the kept report
     (one GraphQL query, one ls-remote, a few seconds). Only a change runs the git
     merge-tree checks, which hr-gate already keeps per head SHA.

The checks themselves stay in hr-gate (HR_GATE, default ~/bin/hr-gate), loaded with runpy.
Does not move cards or write the queue.
"""
import argparse
import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import board, proc

GATE = os.environ.get('HR_GATE', os.path.expanduser('~/bin/hr-gate'))
CACHE = Path(os.environ.get('SWARM_FLOW_STATUS_CACHE',
                            str(Path.home() / '.cache' / 'swarm-flow-status.json')))
REPO = 'tangentcode/platform'
COLUMNS = ('Human Review', 'Pending', 'In Progress', 'Auto Review')  # hr-gate's internal names

# The board comes from the shared snapshot (boardcache): open items only, filtered on the
# server; columns are still matched by option id, never by name.


def read_board(gql, max_age=None):
    """(items, prs). items: hr-gate list_board_items rows for the open board items. prs: {n:
    PR dict in hr-gate's fetch() shape} for the OPEN platform PRs in COLUMNS. From the shared
    board snapshot (boardcache), which has the status-change timeline of each open PR."""
    from . import boardcache
    snap = boardcache.snapshot(gql, max_age)
    items, prs = boardcache.item_rows(snap), {}
    for it, c in boardcache.open_prs(snap):
        st = 'Pending' if boardcache.col(it) == 'Pending' else boardcache.col(it)
        if st in COLUMNS:
            pr = dict(c)
            pr.pop('repository', None)
            prs[c['number']] = pr
    return items, prs


def ls_heads(url, run=subprocess.run):
    """{branch: sha} for every branch on origin, from ONE git ls-remote (proc.sh timeout)."""
    r = proc.sh('git', 'ls-remote', '--heads', url, check=False, who='flow-status', run=run)
    if r.returncode:
        raise RuntimeError(f"git ls-remote failed: {(r.stderr or '').strip()[:200]}")
    heads = {}
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].startswith('refs/heads/'):
            heads[parts[1][len('refs/heads/'):]] = parts[0]
    return heads


def relevant_heads(heads, prs):
    """main plus each PR branch and its preview tips (<branch>-premerge; an old -vN): all the
    report reads from ls-remote."""
    pats = [re.compile(re.escape(p.get('headRefName') or '') + r'(-v\d+|-premerge)?') for p in prs.values()]
    return {k: v for k, v in sorted(heads.items()) if k == 'main' or any(p.fullmatch(k) for p in pats)}


def fingerprint(items, prs, heads, queue_text, active):
    """A hash of everything the report depends on. Same inputs, same report."""
    rows = sorted((i['status'] or '', i['number'] or 0, i['state'] or '') for i in items
                  if i.get('typename') == 'PullRequest' and i.get('status') in COLUMNS)
    blob = json.dumps([rows, {str(k): prs[k] for k in sorted(prs)}, relevant_heads(heads, prs),
                       queue_text, active], sort_keys=True)
    return hashlib.sha1(blob.encode()).hexdigest()


def install(g, items, prs, heads):
    """Point hr-gate's readers at the data read above, so its logic makes no REST call.
    A PR not seeded here (a stacked base) still goes through hr-gate's own fetch()."""
    g['_pr_cache'].update(prs)
    g['list_board_items'] = lambda refresh=False: items
    g['remote_sha'] = lambda branch: heads.get(branch)
    g['_remote_heads_cache'] = sorted(heads)
    g['_hr_cache'] = None


def report(g):
    """The report lines (no header). The logic is the old ~/bin/flow-status, unchanged."""
    out = []
    say = out.append

    def title_of(n):
        try:
            return (g['fetch'](n).get('title') or '')[:60]
        except Exception:
            return ''

    target, ip_max = g['PENDING_TARGET'], g['IN_PROGRESS_MAX']
    with g['ScratchRepo']() as scratch:
        hr = g['list_hr_prs']()
        nhr, fits = len(hr), []
        say(f"Human Review: {nhr} (no cap)" + ('' if hr else ' (empty)'))
        for p in hr:
            try:
                ok, kind, why, base = g['hr_fit'](p['pr'], hr, scratch, in_hr=True)
                tag = ('OK ' if ok else 'FAIL ') + why
            except RuntimeError as e:
                ok, tag = None, f"ERROR ({e})"
            fits.append((p['number'], ok, tag))
            say(f"  #{p['number']} {p['branch']} {p['head'][:8]}  {title_of(p['number'])}  [{tag}]")

        raw_pending = g['queue_from_board_or_file']()
        pending = g['conflict_sorted_pending'](scratch, raw_pending, hr) if raw_pending else []
        npen = len(pending)
        refill = npen < target
        say(f"{board.shown(board.STAGING)}: {npen}/{target} (sorted by conflict count)" + ("  refill needed" if refill else ""))
        if not pending:
            say("  (empty)")
        for r in pending:
            c = r.get('conflicts')
            clabel = "independent" if c == 0 else f"{c} conflict(s)"
            say(f"  #{r['pr']} {r['branch']}  tip={r.get('vn_branch') or r['branch']}  "
                f"{clabel}  entered {r['entered']}")

        ip = g['list_column_prs']('In Progress')
        ar = g['list_column_prs']('Auto Review')
        ip_n = len(ip)
        over = f"  over max {ip_max}" if ip_n > ip_max else f"  (max {ip_max})"
        say(f"In Progress: {ip_n}{over}")
        for p in ip:
            draft = " draft" if (p.get('pr') or {}).get('isDraft') else ""
            say(f"  #{p['number']} {p['branch']}{draft}  {title_of(p['number'])}")
        if ar:
            say(f"Auto Review: {len(ar)}")
            for p in ar:
                say(f"  #{p['number']} {p['branch']}  {title_of(p['number'])}")

        ready = g['ready_next_candidate'](scratch, hr, pending)
        if ready:
            c = ready.get('conflicts')
            how = "conflict-free" if c == 0 else f"{c} conflict(s); needs or uses a preview tip"
            say(f"ready-next: #{ready['pr']} {ready.get('branch')} ({how})")
        else:
            say("ready-next: (none)")

        status, why = invariant(fits)
        say(f"invariant: {status}  {why}")
        if refill:
            say("refill needed")
    return out


def invariant(fits):
    """(OK|VIOLATED, reason) for Human Review (tangentswarm #210). fits: [(PR number, ok,
    tag)] from hr-gate's hr_fit for each Human Review PR against main and the others (ok None:
    the check could not run). The count is never a violation: no cap, no target, and an
    empty Human Review is fine (finished work without the label goes to Ready)."""
    bad = [f"#{n} {tag}" for n, ok, tag in fits if ok is False]
    if bad:
        return "VIOLATED", "a Human Review PR does not merge cleanly with main and the others: " + '; '.join(bad)
    unknown = [f"#{n}" for n, ok, _ in fits if ok is None]
    if unknown:
        return "OK", "invariant holds for the PRs checked; not checked: " + ', '.join(unknown)
    return "OK", "invariant holds"


def load_cache(path=None):
    try:
        d = json.loads((path or CACHE).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(d, path=None):
    path = path or CACHE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(d))
    os.replace(tmp, path)


def _read(path):
    try:
        return Path(path).read_text()
    except OSError:
        return ''


def _active():
    try:
        return board.active_fast_track()
    except Exception:
        return None


def run(g, fresh=False, cache_path=None, heads_of=ls_heads, now=None):
    """Lines of the report: the kept one when nothing changed, else a new one."""
    now = now or datetime.now(g['ET'])
    items, prs = read_board(g['gql'])
    heads = heads_of(g['origin_url']())
    fp = fingerprint(items, prs, heads, _read(g['QUEUE_PATH']), _active())
    head = f"flow-status {now:%-I:%M %p} ET"
    kept = load_cache(cache_path)
    if not fresh and kept.get('fp') == fp and isinstance(kept.get('lines'), list):
        return [f"{head}  (no change since {kept.get('at', '?')})"] + kept['lines']
    install(g, items, prs, heads)
    lines = report(g)
    save_cache(dict(fp=fp, at=f"{now:%-I:%M %p}", lines=lines), cache_path)
    return [head] + lines


def main(argv=None):
    ap = argparse.ArgumentParser(prog='flow-status', description=__doc__.split('\n')[0])
    ap.add_argument('--fresh', action='store_true', help='ignore the report cache')
    a = ap.parse_args(argv)
    try:
        g = runpy.run_path(GATE, run_name='flow_status')
        print('\n'.join(run(g, fresh=a.fresh)))
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        from . import gqlmeter
        if gqlmeter.limited(e):  # no retry, no other token: say when it comes back
            reset = getattr(e, 'reset', None)
            print(f"flow-status: GitHub GraphQL rate limit; it resets at {gqlmeter.when(reset)}", file=sys.stderr)
            return 75
        print(f"flow-status error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
