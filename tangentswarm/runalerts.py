"""Failed workflow runs: one alert per run, never a re-report (tangentswarm #322).

Rule (Michal, 2026-12-07): a failed workflow run is surfaced as a failure alert once. After
the first alert the same run is never reported again. Incident: the "Deploy swarm-tmux"
workflow was removed in #269, but its last five failed runs were still the newest entries of
the repo's run list, and a later pass flagged them again as five new failures.

So every path that reads runs (the webhook, the watchdog sweep, the bot check CLI) goes
through check() here:
  - the record (RECORD, under ~/.local/state/swarm-flow) keys each run by repo and run id.
    A run in the record is never alerted again. The check, the send and the mark run under
    one lock, and a run is marked only after a delivered notice, so a failed send is tried
    again on the next pass;
  - a failed run of a workflow that is gone (its workflow is deleted, or its file is no longer
    on the default branch) is reported once, grouped per workflow, with "the workflow is gone";
  - a failure is resolved when a later run of the same workflow on the same branch succeeds.
    A failure that a newer success already replaced is not alerted at all, and a late event of
    an old failure (older than the newest success) is not alerted either;
  - a new failure is alerted on the pass that first sees it: this dedupes, it never delays.

CLI:
  python -m tangentswarm.runalerts check REPO [--dry]   alert new failures once (exit 1 when some)
  python -m tangentswarm.runalerts status REPO          the alerted failures not resolved yet
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import sys
import time
from pathlib import Path

FAILED = ('failure', 'timed_out', 'startup_failure')
RECORD = Path(os.environ.get('SWARM_RUN_ALERTS',
                             str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'run-alerts.json')))
WORKFLOWS_DIR = '.github/workflows/'


def _now_iso(t=None):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() if t is None else t))


def run_key(repo, w):
    """The record key of run w: repo-qualified (a run id alone says nothing about the repo)."""
    return f"{repo}#{int(w['id'])}"


def wf_path(w):
    """The workflow file of run w, without the @ref that newer API answers add."""
    return (w.get('path') or '').split('@', 1)[0]


def wf_key(w):
    return str(w.get('workflow_id') or wf_path(w) or w.get('name') or '')


def ok_key(repo, w):
    """The key of the newest success of one workflow on one branch."""
    return f"{repo}|{wf_key(w)}|{w.get('head_branch') or ''}"


def _order(w):
    """The order of one run attempt: (created_at, run id, run_attempt). A re-run keeps the
    run id and created_at, so its higher attempt is what makes it later (Codex on PR #339)."""
    return [w.get('created_at') or '', int(w.get('id') or 0), int(w.get('run_attempt') or 1)]


def _as_order(v):
    """A stored order: a list, or a bare created_at string of an older record."""
    if isinstance(v, (list, tuple)) and v:
        return [str(v[0] or ''), int(v[1] or 0) if len(v) > 1 else 0, int(v[2] or 0) if len(v) > 2 else 0]
    return [str(v or ''), 0, 0]


def _later(a, b):
    """True when stored order a is after order b."""
    return _as_order(a) > _as_order(b)


def failed(w):
    return (w.get('status') in (None, 'completed') and w.get('conclusion') in FAILED and bool(w.get('id')))


def is_gone(w, live):
    """True when run w's workflow no longer exists. live: {'paths': the workflow files on the
    default branch, 'deleted': ids of deleted workflows}, or None when unknown (never gone)."""
    if live is None:
        return False
    if str(w.get('workflow_id') or '') in live.get('deleted', ()):
        return True
    path = wf_path(w)
    return path.startswith(WORKFLOWS_DIR) and path not in live.get('paths', ())


# -- the record ---------------------------------------------------------------------------------

def _empty():
    return {'runs': {}, 'ok': {}}


def load(path=None):
    path = Path(path or RECORD)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    out = _empty()
    out['runs'].update(data.get('runs') or {})
    out['ok'].update(data.get('ok') or {})
    return out


def save(data, path=None):
    """Atomic write (temp file plus rename). Call it under locked()."""
    path = Path(path or RECORD)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    os.replace(tmp, path)


@contextlib.contextmanager
def locked(path=None):
    """One interprocess lock across the read, the send and the write of the record."""
    path = Path(path or RECORD)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


# -- the pure part ------------------------------------------------------------------------------

def newest_ok(repo, runs, data):
    """{ok_key: the order (_order) of the newest successful attempt}: the record's, raised by
    the successes in runs. A successful re-run of a failed run counts (same id, higher attempt)."""
    ok = {k: _as_order(v) for k, v in (data.get('ok') or {}).items()}
    for w in runs:
        if w.get('conclusion') == 'success' and w.get('id'):
            k = ok_key(repo, w)
            if k not in ok or _later(_order(w), ok[k]):
                ok[k] = _order(w)
    return ok


def triage(repo, runs, data, live=None):
    """(new, gone, resolved) for runs of repo against the record data (no I/O).
    new: failed runs to alert now; gone: failed runs of a gone workflow, never alerted;
    resolved: failed runs (alerted or not) that a later success of the same workflow on the
    same branch replaced and that the record does not show as resolved yet."""
    ok = newest_ok(repo, runs, data)
    seen = data.get('runs') or {}
    new, gone, resolved, keys = [], [], [], set()
    for w in sorted(runs, key=_order):
        if not failed(w):
            continue
        k = run_key(repo, w)
        if k in keys:  # the same run twice in one read
            continue
        keys.add(k)
        later_ok = ok_key(repo, w) in ok and _later(ok[ok_key(repo, w)], _order(w))
        if k in seen:
            if later_ok and not seen[k].get('resolved_at'):
                resolved.append(w)
            continue
        if later_ok:
            resolved.append(w)
        elif is_gone(w, live):
            gone.append(w)
        else:
            new.append(w)
    return new, gone, resolved


def entry(w, gone=False):
    return {'workflow': wf_key(w), 'name': w.get('name') or wf_path(w), 'branch': w.get('head_branch') or '',
            'created_at': w.get('created_at') or '', 'order': _order(w), 'conclusion': w.get('conclusion'),
            'url': w.get('html_url') or '', 'gone': bool(gone)}


def resolve_record(repo, data, ok, t):
    """Mark every alerted run of repo resolved when a later success of its workflow on its
    branch is known (a success event can come alone, after the failure). Returns the keys."""
    done = []
    prefix = f"{repo}#"
    for k, e in (data.get('runs') or {}).items():
        if not k.startswith(prefix) or e.get('resolved_at'):
            continue
        newest = ok.get(f"{repo}|{e.get('workflow')}|{e.get('branch') or ''}")
        if newest is not None and _later(newest, e.get('order') or e.get('created_at')):
            e['resolved_at'] = t
            done.append(k)
    return done


def _names(runs):
    out = []
    for w in runs:
        n = w.get('name') or wf_path(w) or wf_key(w)
        if n not in out:
            out.append(n)
    return ', '.join(f'"{n}"' for n in out)


def notice(repo, new, gone):
    """The plain-English notice: each new failure, and each gone workflow once."""
    parts = []
    if new:
        lines = [f'"{w.get("name") or wf_path(w)}" on {w.get("head_branch") or "?"} '
                 f'({w.get("conclusion")}) {w.get("html_url") or ""}'.rstrip() for w in new[:10]]
        more = f" and {len(new) - 10} more" if len(new) > 10 else ''
        parts.append(f"{len(new)} workflow run(s) failed in {repo}: " + '; '.join(lines) + more + '.')
    by_wf = {}
    for w in gone:
        by_wf.setdefault(wf_key(w), []).append(w)
    for runs in by_wf.values():
        newest = max(runs, key=_order)
        parts.append(f"{len(runs)} failed run(s) of {_names(runs)} in {repo}: the workflow is gone "
                     f"(deleted, or its file is no longer on the default branch). The newest: "
                     f"{newest.get('html_url') or newest.get('id')}. They are not reported again.")
    return ' '.join(parts)


# -- I/O ------------------------------------------------------------------------------------------

def _gh(path, sh=None, paginate=False):
    """The pages of one gh api read (a list). sh(path) answers one page in a test.
    Raises RuntimeError on a failed read; a 404 says so in the message."""
    from . import proc
    if sh is not None:
        return [sh(path)]
    argv = ['gh', 'api'] + (['--paginate', '--slurp'] if paginate else []) + [path]
    r = proc.sh(*argv, check=False, who='swarm-runalerts')
    if r.returncode:
        raise RuntimeError(f"{path}: {(r.stderr or r.stdout).strip()[:160]}")
    data = json.loads(r.stdout or 'null')
    return data if paginate else [data]


def read_runs(repo, sh=None):
    """The newest 100 completed runs of repo (REST, one page: older runs were judged on
    earlier passes), without the runs of a PR: the CI handler relays those to the PR's
    worker (Codex on PR #339). Raises RuntimeError on a failed read."""
    return [w for page in _gh(f'repos/{repo}/actions/runs?status=completed&per_page=100', sh)
            for w in (page or {}).get('workflow_runs') or [] if not w.get('pull_requests')]


def read_live(repo, sh=None):
    """{'paths', 'deleted'} of repo's workflows, or None when it cannot be read (then no run
    counts as gone: a failed read never hides a new failure). No workflows folder on the
    default branch (a 404) means every workflow file is gone."""
    try:
        wfs = [w for page in _gh(f'repos/{repo}/actions/workflows?per_page=100', sh, paginate=True)
               for w in (page or {}).get('workflows') or []]
    except Exception:
        return None
    try:
        files = _gh(f'repos/{repo}/contents/{WORKFLOWS_DIR.rstrip("/")}', sh)[0] or []
    except RuntimeError as e:
        if '404' not in str(e) and 'Not Found' not in str(e):
            return None
        files = []
    except Exception:
        return None
    deleted = {str(w.get('id')) for w in wfs if str(w.get('state') or '').startswith('deleted')}
    return {'paths': {f.get('path') for f in files if isinstance(f, dict) and f.get('path')}, 'deleted': deleted}


def send_notice(text, key):
    """Deliver one notice to Michal (the stall webhook, or a swarmbot wake). (ok, note)."""
    from . import stall
    return stall.send(text, key, kind='ci-failed')


def check(repo, runs=None, live=None, read_live_too=True, send=None, sh=None, path=None, now=None, dry=False):
    """The shared run check of every path. runs: the runs to judge (None: read the newest
    completed runs of repo). live: the repo's workflows (None with read_live_too: read them).
    Alerts the new failures and the gone workflows once, resolves the failures that a later
    success replaced, and returns {'new', 'gone', 'resolved', 'suppressed', 'sent', 'note'}."""
    if runs is None:
        runs = read_runs(repo, sh)
    runs = [w for w in runs or () if w.get('id')]
    if live is None and read_live_too and any(failed(w) for w in runs):
        live = read_live(repo, sh)
    t = _now_iso(now)
    with locked(path):
        data = load(path)  # read again under the lock: another process may have alerted since
        new, gone, resolved = triage(repo, runs, data, live)
        out = {'new': new, 'gone': gone, 'resolved': resolved, 'sent': False, 'note': '',
               'suppressed': len([w for w in runs if failed(w) and run_key(repo, w) in data['runs']])}
        if dry:
            out['note'] = 'dry run: nothing sent or recorded'
            return out
        if new or gone:
            key = f"runs:{repo}:" + hashlib.sha1(','.join(str(w['id']) for w in new + gone).encode()).hexdigest()[:12]
            sent, note = (send or send_notice)(notice(repo, new, gone), key)
            out['sent'], out['note'] = bool(sent), note
            if not sent:  # record the outcome, not the attempt: the next pass tries again
                out['note'] = f'the failure notice was not delivered ({note}); the next pass tries again'
            else:
                for w in new + gone:
                    data['runs'][run_key(repo, w)] = dict(entry(w, gone=w in gone), alerted_at=t)
        for w in resolved:
            data['runs'].setdefault(run_key(repo, w), entry(w))['resolved_at'] = t
        data['ok'] = newest_ok(repo, runs, data)
        resolve_record(repo, data, data['ok'], t)
        save(data, path)
    return out


def open_failures(repo, path=None):
    """The alerted runs of repo not resolved yet: [(key, entry)], oldest first."""
    data = load(path)
    rows = [(k, e) for k, e in data['runs'].items()
            if k.startswith(f"{repo}#") and e.get('alerted_at') and not e.get('resolved_at') and not e.get('gone')]
    return sorted(rows, key=lambda r: r[1].get('created_at') or '')


def summary(repo, res):
    """One log line of a check result."""
    bits = []
    if res['new']:
        bits.append(f"{len(res['new'])} new failure(s): {_names(res['new'])}")
    if res['gone']:
        bits.append(f"{len(res['gone'])} failed run(s) of a gone workflow: {_names(res['gone'])}")
    if res['resolved']:
        bits.append(f"{len(res['resolved'])} resolved by a later success")
    if res['suppressed']:
        bits.append(f"{res['suppressed']} already alerted (not again)")
    line = f"{repo}: " + ('; '.join(bits) if bits else 'no failed run to alert')
    return line + (f" ({res['note']})" if res.get('note') else '')


def sweep(repos=None, sh=None, out=None):
    """The watchdog pass: check() on each swarm-flow repo, not of a tracking-only board (its runs
    wake nobody, tangentswarm #1017). Returns the log lines."""
    from . import board
    lines = []
    if repos is None:
        repos = [r for r in board.flow_repos() if not board.for_repo(r).tracking_only]
    for repo in repos:
        try:
            lines.append('runs: ' + summary(repo, check(repo, sh=sh)))
        except Exception as e:  # one repo failing never stops the others
            lines.append(f"runs: {repo}: {type(e).__name__}: {str(e)[:200]}")
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python -m tangentswarm.runalerts', description=__doc__.split('\n')[0])
    ap.add_argument('cmd', choices=['check', 'status'])
    ap.add_argument('repo', help='owner/repo')
    ap.add_argument('--dry', action='store_true', help='check: show, but send and record nothing')
    a = ap.parse_args(argv)
    if a.cmd == 'status':
        rows = open_failures(a.repo)
        for k, e in rows:
            print(f"{k} \"{e.get('name')}\" on {e.get('branch')} ({e.get('conclusion')}) alerted {e.get('alerted_at')} "
                  f"{e.get('url')}".rstrip())
        if not rows:
            print(f"{a.repo}: no alerted failure is open")
        return 0
    res = check(a.repo, dry=a.dry)
    print(summary(a.repo, res))
    for w in res['new'] + res['gone']:
        print(f"  {run_key(a.repo, w)} \"{w.get('name')}\" on {w.get('head_branch')} ({w.get('conclusion')}) "
              f"{w.get('html_url') or ''}".rstrip())
    return 1 if res['new'] or res['gone'] else 0


if __name__ == '__main__':
    sys.exit(main())
