"""Make the tmux server and the agents session again, and wake the workers that ended with them
(tangentswarm #1013).

2026-12-29 5:07:40 PM ET: a signal to every process of the user stopped the user's systemd, the
tmux server and every worker. The services came back, tmux did not, and no launch or wake could
work until a person made the session again. swarm-promoted now runs check() every EVERY s:

  server   No tmux server: `tmux new-session` runs in a scope of its own (systemd-run --scope), so
           the server is not in the cgroup of swarm-promoted and a restart of the daemon does not
           kill it. It gets a small clean environment, not the daemon's. A server without the
           agents session gets only the session.
  panes    A new server counts its pane ids from %0 again, so the pane id of an older park row can
           name the pane of another worker. Each park row from before the start of the server gets
           a pane id that no tmux has (GONE + session), and parking.wake then opens a new window
           for it (tangentswarm #408).
  workers  Each check records the worker Claudes that run (STATE). When the server or the session
           is another one than in the record, those workers ended with the old one: each gets a
           park row and a held wake, and parking.retry_held (platform: the revive queue) resumes
           it under the normal caps, after it reads the PR and its card again. A session that was
           parked before stays parked: it was idle, and its next work wakes it.

The record names the new server only after every worker was handled, so a daemon that stops in the
middle does the rest at its next check. Each step can run twice.

At boot (tangentswarm #1023) deploy/swarm-tmux.service runs start() once, before swarm-promoted:
`python -m tangentswarm.tmuxrecover` makes the server and the session. It leaves the record alone,
so the first check() of the daemon sees another server and keeps the wakes of the workers.
"""
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import parking, tmux
from .registry import SHELL_ARGV, as_pid

ENABLED = os.environ.get('SWARM_TMUX_RECOVER', '1') not in ('0', '', 'no', 'off')
EVERY = float(os.environ.get('SWARM_TMUX_RECOVER_EVERY', '15'))  # s between two checks
STATE = Path(os.environ.get('SWARM_TMUX_WORKERS', str(parking.STATE_DIR / 'tmux-workers.json')))
# s a worker that is not seen any more stays in the record. A shutdown ends the Claudes before the
# tmux server: a check in between sees a server with no worker.
KEEP = float(os.environ.get('SWARM_TMUX_RECOVER_KEEP', '120'))
LOCK_WAIT = 20.0     # s that start() waits for a check that runs
TRIES = 5            # checks that try to wake a worker whose record or queue cannot be written
SESSION = parking.SESSION
WINDOW = 'shell'     # the first window of a new session: a plain shell
GONE = '%gone-'      # the pane id of a park row whose pane ended with its tmux server
NOTE = 'its tmux server ended'
TEXT = ('The tmux server stopped and ended your session in the middle of your work. Nothing that you '
        'started in the background runs any more. Check git status, then go on with your work.')
# what a new tmux server gets of the environment of the daemon: no SWARM_* setting, no secret
KEEP_ENV = ('HOME', 'USER', 'LOGNAME', 'SHELL', 'PATH', 'LANG', 'LC_ALL', 'TMUX_TMPDIR')


def run_cmd(argv):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)


@contextmanager
def _lock():
    """Yields False when another check runs."""
    STATE.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE.with_name(STATE.name + '.lock'), 'a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def load():
    try:
        d = json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def save(d):
    tmp = STATE.with_name(f'{STATE.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, sort_keys=True))
    os.replace(tmp, STATE)


# -- the server and the session ---------------------------------------------------------------

def look(run):
    """(a server runs, it has the agents session). Raises when tmux gives no clear answer."""
    r = run(['tmux', 'list-sessions', '-F', '#{session_name}'])
    if r.returncode == 0:
        return True, SESSION in r.stdout.splitlines()
    if tmux._no_server(r.stderr):
        return False, False
    raise RuntimeError(f"cannot list the tmux sessions: {(r.stderr or '').strip()[:200]}")


def server_id(run):
    """(id, start time) of the server and its agents session: another id is another server or
    another session."""
    r = run(['tmux', 'display-message', '-p', '-t', f'{SESSION}:', '#{pid} #{start_time} #{session_created}'])
    parts = r.stdout.split()
    if r.returncode or len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise RuntimeError(f"cannot read the tmux server: {(r.stderr or r.stdout or '').strip()[:200]}")
    return ' '.join(parts), int(parts[1])


def create(run, server):
    """Make the agents session, and the server in a scope of its own when none runs. Raises when
    the session is not there after it."""
    home = os.path.expanduser('~')
    argv = ['tmux', 'new-session', '-d', '-s', SESSION, '-n', WINDOW, '-c', home, '--',
            *tmux.scope_argv(WINDOW, SHELL_ARGV)]
    if not server:
        env = {k: os.environ[k] for k in KEEP_ENV if os.environ.get(k)}
        env.update(HOME=home, XDG_RUNTIME_DIR=f'/run/user/{os.getuid()}')
        argv = ['/usr/bin/env', f"XDG_RUNTIME_DIR={env['XDG_RUNTIME_DIR']}",
                'systemd-run', '--user', '--quiet', '--scope', '--collect', '--expand-environment=no',
                f'--unit=swarm-tmux-server-{uuid.uuid4().hex[:12]}', '--',
                '/usr/bin/env', '-i', *(f'{k}={v}' for k, v in env.items()), *argv]
    r = run(argv)
    if not look(run)[1]:
        raise RuntimeError(f"the {SESSION} session was not made (exit {r.returncode}): "
                           f"{(r.stderr or '').strip()[:300]}")


# -- the park rows of an older server --------------------------------------------------------------

def free_panes(start, path=None, legacy=None):
    """Give each active park row from before start (epoch s) a pane id that no tmux has. The new
    row has the time of the old one: a row that another process adds meanwhile stays the last."""
    n = 0
    for rec in parking.active(path, legacy).values():
        if rec.get('pane', '').startswith(GONE) or parking.at_key(rec) >= start:
            continue
        parking.append('park', path=path, at=rec['at'], note=rec.get('note'),
                       **parking._carry(rec, pane=GONE + (rec.get('session') or uuid.uuid4().hex)))
        n += 1
    return n


# -- the workers ----------------------------------------------------------------------------------

def workers(ops, now):
    """{worktree: record} of the worker Claudes that run in the agents session now."""
    from . import sanity
    from .agents import Listing
    out, table, pats, once = {}, ops.procs(), parking._excludes(), Listing()
    for p in parking.list_panes(ops):
        if p['dead'] or p['session'] != SESSION:
            continue
        with once:
            agent, pid = ops.agent(p['pane'])
        if agent != 'claude' or not pid:
            continue
        cwd = ops.show(p['pane'], '#{pane_current_path}')
        root = str(sanity.worktree_root(cwd) or cwd)
        repo = parking._repo_of(root)
        if not repo or parking._never(p, root, table, as_pid(pid), pats):
            continue
        sid = ops.session_of(pid, root)
        if not sid:
            continue
        branch = sanity.git_info(root)[1] or ''
        out[root] = dict(session=sid, window=p['window'], branch=branch, repo=repo, seen=now,
                         pr=parking.window_pr(p['window'], repo, branch) or '')
    return out


def wake_later(cwd, w, ops, out):
    """Keep the wake of worker w (a record of workers()), which ended with its tmux server."""
    from . import slots
    last = parking.last_rows().get(cwd)  # before the looks below: a row that comes later wins
    rec = last if last and last['event'] == 'park' else None
    if rec and rec.get('note') != NOTE:
        return  # it was parked before the server ended
    if not parking.resumable(dict(w, cwd=cwd)):
        out(f"{w['window']}: its worktree or its transcript is gone: not resumed")
        return
    if ops.second_claude(cwd):
        return  # it runs again
    if not rec and not parking.append(
            'park', when=lambda: parking.last_rows().get(cwd) == last, session=w['session'], pane=GONE + w['session'],
            window=w['window'], cwd=cwd, branch=w['branch'], repo=w['repo'], pr=w['pr'], note=NOTE,
            ticket=parking.ticket_of(w['window'])):
        return  # resumed, parked or removed meanwhile
    if not w['pr'] or not w['branch']:
        out(f"{w['window']}: parked (session {w['session']}); its window names no PR, so nothing wakes it")
        return
    if w['repo'] == slots.REPO:  # platform: the rework slots and the revive queue
        slots.queue_revive(w['pr'], TEXT, NOTE, branch=w['branch'], keep=True)  # a waiting one resumes it
    else:
        parking.hold_wake(w['repo'], w['pr'], w['branch'], text=TEXT, why=NOTE, only=True)
    out(f"{w['window']}: parked (session {w['session']}); its wake is kept")


def recover(st, ops, out):
    """wake_later for each worker of record st. The workers that could not be handled."""
    left = {}
    for cwd, w in (st.get('workers') or {}).items():
        try:
            wake_later(cwd, w, ops, out)
        except Exception as e:
            left[cwd] = w
            out(f"{w.get('window')}: its wake was not kept: {type(e).__name__}: {str(e)[:200]}")
    return left


def start(run=run_cmd, out=print, sleep=time.sleep, clock=time.monotonic):
    """Make the server and the agents session when they are not there (at boot, #1023). A check
    that runs is waited for, so two callers never make two. Raises when the session cannot be
    made; each step can run again."""
    end = clock() + LOCK_WAIT
    while True:
        with _lock() as got:
            if got:
                server, session = look(run)
                if not session:
                    create(run, server)
                    out(f"made the {SESSION} session" + ('' if server else ' in a new tmux server'))
                # before the first check: no wake may type into a pane of the new server
                free_panes(server_id(run)[1])
                return
        if clock() >= end:
            raise RuntimeError(f"another check holds {STATE}.lock for more than {LOCK_WAIT:g} s")
        sleep(0.5)


def check(run=run_cmd, ops=None, out=print, now=None):
    """One check. Returns 'busy' (another check runs), 'retry' (a worker is left for the next
    check), 'recovered' (another server or session than in the record) or 'ok'. Raises when tmux
    cannot be read or the session cannot be made: the next check tries again."""
    ops = ops or parking.Ops()
    now = time.time() if now is None else now
    with _lock() as got:
        if not got:
            return 'busy'
        server, session = look(run)
        if not session:
            create(run, server)
            out(f"made the {SESSION} session again" + ('' if server else ' in a new tmux server'))
        key, start = server_id(run)
        st = load()
        fresh = st.get('server') != key
        if fresh:
            n = free_panes(start)
            if n:
                out(f"{n} park row(s) named a pane of an older tmux server")
            left = recover(st, ops, out)
            tries = int(st.get('tries') or 0) + 1
            if left and tries < TRIES:
                save(dict(st, workers=left, tries=tries))
                return 'retry'
            st = {}
        live = workers(ops, now)
        kept = {k: w for k, w in (st.get('workers') or {}).items() if now - w['seen'] <= KEEP}
        save({'server': key, 'workers': {**kept, **live}})
        return 'recovered' if fresh else 'ok'


def main():
    try:
        start()
    except Exception as e:
        print(f"swarm-tmux: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
