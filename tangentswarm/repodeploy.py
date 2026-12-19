"""Optional per-repo deploy unit, started on a merge to main (tangentswarm #689).

A repo that opts in names a systemd unit in config.toml. After a merge into its deploy branch
(default main), swarm-webhook starts that unit without a wait. No GitHub Actions, no model call.

    [deploy_on_merge]
    "tangentcode/implish" = { unit = "deploy-hook-reconcile.service", scope = "system" }

Keys of one entry (a plain string is the unit, with the defaults):
  unit        the unit to start (required)
  scope       "user": systemctl --user start --no-block UNIT (the default)
              "system": sudo -n /usr/bin/systemctl start --no-block UNIT (a narrow sudoers line)
  branch      the branch whose merges deploy (default "main")
  remote      the git remote the reconcile pass reads with ls-remote
              (default https://github.com/OWNER/REPO.git)
  deploy_sha  optional: a file that holds the sha the host serves (.deploy-sha). With it, the
              reconcile pass starts the unit while the file is not the branch head.

A repo with no entry keeps the old behavior: nothing is started. An entry with a bad unit name,
scope or repo name is ignored (and named by `swarm-repo-deploy config`).

Host contract: the unit is idempotent. It checks its .deploy-sha against origin/<branch>,
builds, and swaps an atomic symlink. So an extra start is cheap, and a start while the unit
runs is a no-op that the reconcile pass (or the host's own timer) catches later.

Rules:
  - Only a merge into the configured branch starts the unit. Other branches are ignored.
  - A sha that was started for the repo before is not started again (a duplicate event).
  - A merge event older (merged_at) than the newest merge already started for the repo is
    ignored: that start deployed origin/<branch>, which holds the older merge.
  - The sha is recorded as started only after systemctl returned 0. A failed start records
    nothing but a 'failed' log row, so the next event or pass tries again.
  - A start is only queued (--no-block): it stays 'pending' until its outcome is confirmed
    (Codex on PR #692). The pass confirms it when the host serves the sha (deploy_sha), or,
    with no deploy_sha, when the unit's last run began after the start and its Result is
    success (systemctl show). A run that failed, or that began before the start (a start
    that a running unit absorbed), is started again, at most TRIES times for one head; then
    one 'gave-up' row, and the repo waits for a new head. A running unit is left alone.
  - swarm-promoted runs pass_all() every deploy.PASS_EVERY s: a missed webhook still converges.
  - STATE and LOG are keyed by owner/repo. One lock covers each read-modify-write of STATE.

    swarm-repo-deploy config         the parsed entries (and the ignored ones)
    swarm-repo-deploy log [-n 20]    the last trigger rows
    swarm-repo-deploy pass           one reconcile pass now
"""
import argparse
import fcntl
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from . import config

SECTION = 'deploy_on_merge'
SCOPES = ('user', 'system')
UNIT_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9@_.:\\-]{0,199}$')  # never an option ("-...")
REPO_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
SHA_RE = re.compile(r'^[0-9a-f]{40}$')
KEEP = 50  # started shas kept per repo
TIMEOUT = 20  # s for one systemctl start (it does not wait for the deploy)
TRIES = int(os.environ.get('SWARM_REPO_DEPLOY_TRIES', '3'))  # starts of one head before 'gave-up'
RUNNING = ('active', 'activating', 'reloading', 'deactivating')


def state_dir():
    from . import deploy
    return deploy.state_dir()


def state_path():
    return state_dir() / 'repo-deploy.json'


def log_path():
    return state_dir() / 'repo-deploy.log'


def parse(raw):
    """({repo: entry}, [error lines]) from the [deploy_on_merge] table."""
    out, errors = {}, []
    if not isinstance(raw, dict):
        return out, ([f"[{SECTION}] is not a table"] if raw else [])
    for repo, v in raw.items():
        if isinstance(v, str):
            v = {'unit': v}
        if not isinstance(v, dict):
            errors.append(f"{repo}: not a unit name or a table")
            continue
        unit, scope = str(v.get('unit') or ''), str(v.get('scope') or 'user')
        branch = str(v.get('branch') or 'main')
        if not REPO_RE.match(repo):
            errors.append(f"{repo}: not owner/repo")
        elif not UNIT_RE.match(unit):
            errors.append(f"{repo}: bad unit name {unit!r}")
        elif scope not in SCOPES:
            errors.append(f"{repo}: scope {scope!r} is not one of {', '.join(SCOPES)}")
        elif not branch or branch.startswith('-'):
            errors.append(f"{repo}: bad branch {branch!r}")
        else:
            out[repo] = dict(repo=repo, unit=unit, scope=scope, branch=branch,
                             remote=str(v.get('remote') or f"https://github.com/{repo}.git"),
                             deploy_sha=str(v['deploy_sha']) if v.get('deploy_sha') else None)
    return out, errors


def entries():
    return parse(config.get(SECTION, default={}) or {})[0]


def entry(repo):
    """The deploy entry of repo, or None (the default: disabled)."""
    return entries().get(repo or '')


def action(repo, pr):
    """[the repo_deploy webhook Action] for a closed pull_request, or []: only a merge into the
    configured branch of a repo with an entry, with a full sha (the merge commit, else the head)."""
    e = entry(repo)
    if e is None or not pr.get('merged') or (pr.get('base') or {}).get('ref') != e['branch']:
        return []
    from .webhook import Action
    merged = pr.get('merge_commit_sha') or ''
    sha = merged if SHA_RE.match(merged) else ((pr.get('head') or {}).get('sha') or '')
    if not SHA_RE.match(sha):
        return []
    n = pr.get('number')
    return [Action('repo_deploy', n, f"#{n} merged into {e['branch']}: start {e['unit']}",
                   dict(sha=sha, merged_at=pr.get('merged_at') or ''))]


def argv(e):
    if e['scope'] == 'system':
        return ['sudo', '-n', '/usr/bin/systemctl', 'start', '--no-block', e['unit']]
    return ['systemctl', '--user', 'start', '--no-block', e['unit']]


def _run(argv_, timeout=TIMEOUT):
    from . import deploy
    return deploy.run_cmd(argv_, timeout=timeout)


@contextmanager
def locked():
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_suffix('.lock'), 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def read_state():
    try:
        d = json.loads(state_path().read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def write_state(d):
    p = state_path()
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, p)


def log(row):
    p = log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, 'a') as f:
        f.write(json.dumps(row) + '\n')


def read_log():
    out = []
    try:
        lines = log_path().read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def trigger(repo, sha, pr=None, merged_at=None, source='merge', run=None, now=None, force=False, mono=None):
    """Start the deploy unit of repo for sha, once (force: again). Returns one note line.
    A start that systemd accepted is 'pending' until pass_one confirms its outcome."""
    e = entry(repo)
    if e is None:
        return f"{repo}: no deploy_on_merge entry: nothing to start"
    if not SHA_RE.match(sha or ''):
        return f"{repo}: no deploy start: a full sha is needed (got {sha!r})"
    now = time.time() if now is None else now
    row = dict(at=now, repo=repo, sha=sha, pr=pr, source=source, unit=e['unit'], scope=e['scope'])
    with locked():
        st = read_state()
        rs = st.get(repo) if isinstance(st.get(repo), dict) else {}
        started = list(rs.get('started') or [])
        if sha in started and not force:
            return f"{repo}: deploy unit {e['unit']} was already started for {sha[:8]}: not again"
        newest = rs.get('merged_at') or ''
        if merged_at and newest and merged_at < newest:
            log(dict(row, result='skipped', detail=f"merged at {merged_at}, older than {newest}"))
            return (f"{repo}: no deploy start for {sha[:8]}: merged at {merged_at}, older than the "
                    f"last started merge ({newest})")
        # Codex on PR #692: taken before the start, so a run that began during the call counts
        mono = time.monotonic() if mono is None else mono
        rc, out = (run or _run)(argv(e))
        if rc:
            detail = ' '.join((out or '').split())[-200:]
            log(dict(row, result='failed', rc=rc, detail=detail))
            return f"{repo}: deploy unit {e['unit']} did not start for {sha[:8]}: rc={rc} {detail}"
        prev = rs.get('pending') if isinstance(rs.get('pending'), dict) else {}
        tries = (prev.get('tries') or 0) + 1 if prev.get('sha') == sha else 1
        rs = dict(rs, started=([x for x in started if x != sha] + [sha])[-KEEP:], last=sha, last_at=now,
                  pending=dict(sha=sha, at=now, mono=mono, tries=tries))
        if merged_at and merged_at > newest:
            rs['merged_at'] = merged_at
        st[repo] = rs
        write_state(st)
        log(dict(row, result='started'))
    return f"{repo}: started deploy unit {e['unit']} for {sha[:8]} ({source})"


def head(e, run=None):
    """The sha of the deploy branch on the remote (git ls-remote: no API quota), or ''."""
    rc, out = (run or _run)(['git', 'ls-remote', '--', e['remote'], f"refs/heads/{e['branch']}"], timeout=60)
    sha = out.split()[0] if rc == 0 and out.strip() else ''
    return sha if SHA_RE.match(sha) else ''


def served(e):
    try:
        return Path(os.path.expanduser(e['deploy_sha'])).read_text().strip()
    except (OSError, TypeError):
        return ''


def unit_state(e, run=None):
    """(ActiveState, Result, ExecMainStartTimestampMonotonic in s) of the unit, or None when
    systemctl cannot tell. A read: no sudo, also for a system unit."""
    scope = [] if e['scope'] == 'system' else ['--user']
    rc, out = (run or _run)(['systemctl', *scope, 'show', '-p', 'ActiveState', '-p', 'Result',
                             '-p', 'ExecMainStartTimestampMonotonic', '--', e['unit']])
    if rc:
        return None
    kv = dict(line.split('=', 1) for line in (out or '').splitlines() if '=' in line)
    try:
        began = int(kv.get('ExecMainStartTimestampMonotonic') or 0) / 1e6
    except ValueError:
        return None
    return kv.get('ActiveState') or '', kv.get('Result') or '', began


def _update(repo, fn):
    """fn(repo state) under the lock, written atomically."""
    with locked():
        st = read_state()
        rs = st.get(repo) if isinstance(st.get(repo), dict) else {}
        st[repo] = fn(dict(rs))
        write_state(st)


def _done(e, pend, how, now):
    """Record the confirmed outcome of the pending start (only if it is still the pending one)."""
    def fn(rs):
        if (rs.get('pending') or {}).get('sha') == pend['sha']:
            rs.pop('pending', None)
            rs['deployed'] = pend['sha']
        return rs
    _update(e['repo'], fn)
    log(dict(at=now, repo=e['repo'], sha=pend['sha'], source='pass', unit=e['unit'], scope=e['scope'],
             result='deployed', detail=how))


def pass_one(e, run=None, now=None):
    """The reconcile check of one repo. Returns a note or None (nothing to do)."""
    now = time.time() if now is None else now
    sha = head(e, run=run)
    if not sha:
        return None
    rs = read_state().get(e['repo'])
    rs = rs if isinstance(rs, dict) else {}
    pend = rs.get('pending') if isinstance(rs.get('pending'), dict) else None
    if e.get('deploy_sha') and served(e) == sha:
        if pend:
            _done(e, pend, f"the host serves {sha[:8]}", now)
        return None
    if pend is None:
        if e.get('deploy_sha'):  # the host does not serve the head: start the unit again
            return trigger(e['repo'], sha, source='pass', run=run, now=now, force=True)
        if sha in (rs.get('started') or []):
            return None
        return trigger(e['repo'], sha, source='pass', run=run, now=now)
    if pend.get('gave_up'):
        if pend.get('sha') == sha or sha in (rs.get('started') or []):
            return None  # wait for a new head
        return trigger(e['repo'], sha, source='pass', run=run, now=now)
    state = unit_state(e, run=run)
    if state is None:
        return f"{e['repo']}: cannot read the state of {e['unit']}: the pending start of {pend['sha'][:8]} waits"
    active, result, began = state
    if active in RUNNING:
        return None
    if began >= (pend.get('mono') or 0) and result == 'success' and not e.get('deploy_sha'):
        _done(e, pend, f"{e['unit']} ran after the start: Result=success", now)
        if sha == pend['sha'] or sha in (rs.get('started') or []):
            return None
        return trigger(e['repo'], sha, source='pass', run=run, now=now)
    why = (f"{e['unit']} Result={result or '?'}" if began >= (pend.get('mono') or 0)
           else f"{e['unit']} did not run after the start")
    if e.get('deploy_sha'):
        why += f"; the host does not serve {sha[:8]}"
    tries = pend.get('tries') or 1
    if pend['sha'] == sha and tries >= TRIES:
        def fn(r):
            if (r.get('pending') or {}).get('sha') == sha:
                r['pending'] = dict(r['pending'], gave_up=True)
            return r
        _update(e['repo'], fn)
        log(dict(at=now, repo=e['repo'], sha=sha, source='pass', unit=e['unit'], scope=e['scope'],
                 result='gave-up', detail=f"{why}; {tries} starts"))
        return f"{e['repo']}: gave up on {sha[:8]} after {tries} starts ({why}); a new head starts again"
    log(dict(at=now, repo=e['repo'], sha=pend['sha'], source='pass', unit=e['unit'], scope=e['scope'],
             result='failed', detail=why))
    return trigger(e['repo'], sha, source='pass', run=run, now=now, force=True)


def pass_all(run=None, now=None):
    """swarm-promoted's reconcile pass over every configured repo. Returns the notes."""
    notes = []
    for e in entries().values():
        try:
            note = pass_one(e, run=run, now=now)
        except Exception as ex:  # one repo never stops the rest
            note = f"{e['repo']}: deploy pass failed: {type(ex).__name__}: {str(ex)[:160]}"
        if note:
            notes.append(note)
    return notes


def main(argv_=None):
    ap = argparse.ArgumentParser(prog='swarm-repo-deploy', description=__doc__.split('\n', 1)[0])
    ap.add_argument('cmd', choices=['config', 'log', 'pass'])
    ap.add_argument('-n', type=int, default=20)
    a = ap.parse_args(argv_)
    if a.cmd == 'config':
        ok, errors = parse(config.get(SECTION, default={}) or {})
        for e in ok.values():
            print(f"{e['repo']}: {e['scope']} unit {e['unit']} on {e['branch']}"
                  + (f" (served: {e['deploy_sha']})" if e['deploy_sha'] else ''))
        for x in errors:
            print(f"ignored: {x}")
        if not ok and not errors:
            print(f"no [{SECTION}] entries: no repo deploy starts")
        return 0
    if a.cmd == 'log':
        for r in read_log()[-a.n:]:
            print(f"{r.get('at')} {r.get('repo')} {(r.get('sha') or '')[:8]} {r.get('source')} "
                  f"{r.get('unit')} {r.get('result')}: {(r.get('detail') or '')[:160]}")
        return 0
    for note in pass_all():
        print(note)
    return 0


if __name__ == '__main__':
    sys.exit(main())
