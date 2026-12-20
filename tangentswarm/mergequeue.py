"""tangentswarm #779: watch the local Merge Queue / Staging runner.

The Staging place (stagingplace.py, #211) and its local test runner (localtests.py) run with
no terminal: the place runs in swarm-promoted, and the runner is a detached process in its own
systemd scope (#772). This module gives them a place to watch, and a status to show:

- ensure_window(): one tmux window in the swarm session (WINDOW, default 'merge-queue') that
  runs the follower below. swarm-promoted calls it after each pass, so a window that is gone
  comes back. The window runs no Claude, its name does not match tmux_status.TICKET_RE, and its
  directory is the swarm-flow state directory (not a worktree), so no slot count, park, stall,
  pane watch or merge cleanup sees it as a worker window. The runner itself is not moved: it
  still runs detached in its own scope, with the same records, pid handling, timeout kill and
  #772 retry.
- follow(): the program in that window. It prints the place lines of the cascade log
  ('place: ...') and the log of the local test run of the PR in the place, live. It switches to
  the next run log when a new head starts, and prints an idle line when the runner state
  changes. It never ends by itself.
- status(): what the runner does now, for the Merge Queue indicator of the status page
  (web/server/dump_status.py): the state ('empty', 'running', 'waiting'), a short text, the
  full note, and the time of the last change of the state or of the run's progress.

There is one Staging place (one repo, advance.REPO), so there is one runner and one window.
Set SWARM_MERGE_QUEUE_WINDOW to '' to make no window.
"""
import argparse
import fcntl
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

WINDOW = os.environ.get('SWARM_MERGE_QUEUE_WINDOW', 'merge-queue')
POLL = float(os.environ.get('SWARM_MERGE_QUEUE_POLL', '1'))
TAIL_BYTES = 16 * 1024  # how much of a log the follower shows when it starts on it
PLACE_LINES = 20        # how many old place lines the follower shows at its start
# the settings that the follower must read as swarm-promoted does (the tmux server has its own env)
PASS_ENV = ('SWARM_PLACE_STATE', 'SWARM_CASCADE_LOG', 'SWARM_MERGE_QUEUE_POLL')


def _session():
    from . import tmux_status
    return tmux_status.SESSION


def _state_root():
    from . import localtests
    return Path(localtests.STATE_ROOT)


# -- the status --------------------------------------------------------------------------------

def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _latest(*times):
    vals = [t for t in (_int(x) for x in times) if t]
    return max(vals) if vals else None


def run_activity(run):
    """The time of the last progress of a local run record: the newest of its start, its end,
    its group ends and its log file's last write. None when none is known."""
    if not isinstance(run, dict):
        return None
    times = [run.get('started'), run.get('exec_started_at'), run.get('finished')]
    for g in run.get('groups') or []:
        if isinstance(g, dict):
            times += [g.get('finished'), g.get('started')]
    log = run.get('log')
    if log:
        try:
            times.append(os.stat(log).st_mtime)
        except OSError:
            pass
    return _latest(*times)


def tests_view(cur, run):
    """tangentswarm #799: what the page shows of the tests of the PR in the place, from the
    place's current record and the local run record of its head (or None). Pure.

    None: the place is empty.
    {'on': 'github'}: the tests run on GitHub: the place dispatched the GitHub workflows, or the
    local run of this head timed out and the place fell back to GitHub (#735). No suites.
    {'on': 'none'}: no local run of this entry is known (none yet, a record of another head, or
    a failed or errored run of an earlier entry, which the place runs again). No suites; this
    says nothing about GitHub (Codex P2 on PR #801).
    {'on': 'local', status, error, suites, summary, reused}: the local run of this head; suites
    is [] for a record of an older runner. reused: a pass of an earlier entry of the head, which
    the place takes as it is (stagingplace step_tests_local, Codex P2 on PR #801).
    The suites of an ended run never show 'running' or 'queued' (suiteprogress.settle): a
    runner that died without its own end (#752) left them so."""
    if not isinstance(cur, dict) or not cur.get('pr'):
        return None
    from . import localtests
    if cur.get('dispatched'):
        return {'on': 'github'}
    if not isinstance(run, dict) or run.get('head') != cur.get('head'):
        return {'on': 'none'}
    if localtests.is_timeout(run):
        return {'on': 'github'}
    entered = _int(cur.get('started'))
    fin = _int(run.get('finished'))
    status = run.get('status') or ''
    reused = bool(entered and fin and fin < entered and status != 'running')
    if reused and status != 'pass':
        return {'on': 'none'}  # an earlier entry's failed or errored run: the place runs it again
    from . import suiteprogress
    suites = suiteprogress.settle([x for x in run.get('suites') or [] if isinstance(x, dict)], status)
    return {'on': 'local', 'status': status, 'error': run.get('error') or '',
            'suites': suites, 'summary': suiteprogress.summary(suites), 'reused': reused}


def derive(place, run=None, run_at=None):
    """The status of the runner from the place record and the local run record of the PR in
    the place (or None). Pure: no reads.

    {state, icon, text, note, since, entered, suites, pr, step, waiting}:
    - 'running': a PR is in the place. text '#N step' (and 'D/T suites' when the local run
      records its suites, #799); since is the place's last step or note change
      (current.changed), or the run's newer progress (run_at), whichever is later; entered is
      the time the PR entered the place (current.started), which no step change resets.
    - 'waiting': the place is empty, but PRs wait for it (the Merge Queue). This is not
      'empty': nothing moves, so the age shows a stuck queue. since is the last change: the
      newest waiting entry or the last PR that left the place.
    - 'empty': no PR in the place and none waits. The OK state.
    icon is a worker icon class of the page (.wicon w-<icon>): 'ok', 'working', 'idle', 'error'."""
    place = place if isinstance(place, dict) else {}
    cur = place.get('current') if isinstance(place.get('current'), dict) else None
    waiting = place.get('waiting') if isinstance(place.get('waiting'), dict) else {}
    left = place.get('left') if isinstance(place.get('left'), dict) else {}
    nums = sorted((k for k in waiting if str(k).isdigit()), key=int)
    out = {'pr': None, 'step': '', 'waiting': [int(k) for k in nums], 'entered': None, 'suites': None}
    if cur and cur.get('pr'):
        step = str(cur.get('step') or 'tests')
        run = run if isinstance(run, dict) and run.get('head') == cur.get('head') else None
        since = _latest(cur.get('changed') or cur.get('checked') or cur.get('started'), run_at if run else None)
        status = (run or {}).get('status') or ''
        icon = 'error' if step == 'tests' and status in ('fail', 'error') else 'working'
        note = str(cur.get('note') or f"#{cur['pr']} in the Staging place, step {step}")
        if run and step == 'tests':
            note += f" (local run: {status or '?'}, group {run.get('current_group') or '?'})"
        tv = tests_view(cur, run) or {}
        sm = tv.get('summary') if step == 'tests' else None
        text = f"#{cur['pr']} {step}"
        if sm:
            text += f" {sm['done']}/{sm['total']} suites"
            note += '; suites: ' + ', '.join(_suite_word(x) for x in tv['suites'])
        if nums:
            note += f"; waiting: {', '.join('#' + k for k in nums)}"
        return dict(out, state='running', icon=icon, text=text, note=note, since=since,
                    entered=_int(cur.get('started')), suites=sm, pr=_int(cur['pr']), step=step)
    if nums:
        newest = _latest(*((waiting[k] or {}).get('since') for k in nums if isinstance(waiting[k], dict)))
        since = _latest(newest, left.get('at'))
        return dict(out, state='waiting', icon='idle', text=f"{len(nums)} waiting",
                    note=f"the Staging place is empty; waiting: {', '.join('#' + k for k in nums)}", since=since)
    note = 'the Staging place is empty and no PR waits in the Merge Queue'
    if left.get('pr'):
        note += f"; the last PR to leave was #{left['pr']}" + (f" (to {left['to']})" if left.get('to') else '')
    return dict(out, state='empty', icon='ok', text='empty', note=note, since=_int(left.get('at')))


def _suite_word(x):
    """'vitest running 312/508', 'rs passed 40', 'mna skipped': one suite in the note."""
    st = x.get('status') or '?'
    done, total = x.get('completed') or 0, x.get('total')
    count = f" {done}/{total}" if total else (f" {done}" if done else '')
    return f"{x.get('name') or '?'} {st}{'' if st == 'skipped' else count}"


def current_run(place=None):
    """The local run record of the PR in the place (None when the place is empty or has none)."""
    from . import advance, localtests, stagingplace
    place = stagingplace.load() if place is None else place
    cur = place.get('current') or {}
    head = cur.get('head') or ''
    if not localtests.HEAD_RE.match(head):
        return None
    try:
        return localtests.read_state(cur.get('repo') or advance.REPO, head)
    except (OSError, ValueError):
        return None


def status():
    """The status of the runner now (derive), read from the place record and its run record.
    Never raises: a read error is the state 'unknown'."""
    try:
        from . import stagingplace
        place = stagingplace.load()
        run = current_run(place)
        return derive(place, run, run_activity(run))
    except Exception as e:  # the status page must still show
        return {'state': 'unknown', 'icon': 'none', 'text': 'unknown', 'note': f"{type(e).__name__}: {e}"[:200],
                'since': None, 'pr': None, 'step': '', 'waiting': []}


# -- the tmux window ---------------------------------------------------------------------------

def follow_cmd():
    """The command of the window: this Python and this checkout, as swarm-promoted runs."""
    return [sys.executable, '-m', 'tangentswarm.mergequeue', 'follow']


def window_env():
    """The -e settings of the window: this checkout on PYTHONPATH, and the state paths of the
    caller, so the follower reads the same files as swarm-promoted."""
    src = str(Path(__file__).resolve().parent.parent)
    pp = os.environ.get('PYTHONPATH', '')
    env = {'PYTHONPATH': src if not pp else (pp if src in pp.split(':') else f"{src}:{pp}")}
    for k in PASS_ENV:
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


@contextmanager
def _lock():
    root = _state_root()
    root.mkdir(parents=True, exist_ok=True)
    with open(root / 'merge-queue-window.lock', 'w') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _tmux(args, run=subprocess.run):
    return run(['tmux', *args], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)


def find_window(session=None, run=subprocess.run):
    """(found, pane id, dead) of the window: (None, '', False) when the session is not there or
    tmux fails, (False, '', False) when the session has no such window, (True, '%N', dead) when
    it has one (a live pane first)."""
    session = session or _session()
    try:
        r = _tmux(['list-panes', '-s', '-t', f"{session}:", '-F', '#{window_name}\t#{pane_id}\t#{pane_dead}'], run)
    except (OSError, subprocess.TimeoutExpired):
        return None, '', False
    if r.returncode != 0:
        return None, '', False
    panes = []
    for line in (r.stdout or '').splitlines():
        name, _, rest = line.partition('\t')
        pane, _, dead = rest.partition('\t')
        if name == WINDOW:
            panes.append((dead.strip() not in ('', '0'), pane))
    if not panes:
        return False, '', False
    dead, pane = min(panes)
    return True, pane, dead


def ensure_window(session=None, run=subprocess.run, cmd=None):
    """Make the window when the swarm session has none (tangentswarm #779). Never raises.
    Returns 'off' (no window wanted), 'no session', 'ok' (it is there), 'made', 'restarted' or an
    error text.
    The look and the make hold one lock, and the look is made again under it, so two callers
    make one window, not two. A dead pane (its follower ended) is made again in place."""
    if not WINDOW:
        return 'off'
    session = session or _session()
    try:
        with _lock():
            found, pane, dead = find_window(session, run)
            if found is None:
                return 'no session'  # never make the swarm session itself
            if found and not dead:
                return 'ok'
            cmd = list(cmd or follow_cmd())
            if found:  # the follower ended and the pane stayed (remain-on-exit): start it again there
                r = _tmux(['respawn-pane', '-k', '-t', pane, '-c', str(_state_root()),
                           *[a for k, v in window_env().items() for a in ('-e', f"{k}={v}")], *cmd], run)
                return 'restarted' if r.returncode == 0 else f"respawn-pane failed: {(r.stderr or '').strip()[:200]}"
            args = ['new-window', '-d', '-P', '-F', '#{window_id}', '-t', f"{session}:", '-n', WINDOW,
                    '-c', str(_state_root())]
            for k, v in window_env().items():
                args += ['-e', f"{k}={v}"]
            r = _tmux(args + cmd, run)
            if r.returncode != 0:
                return f"new-window failed: {(r.stderr or '').strip()[:200]}"
            wid = (r.stdout or '').strip()
            if wid:  # keep the name: the follower must not rename it to 'python'
                _tmux(['set-option', '-w', '-t', wid, 'automatic-rename', 'off'], run)
                _tmux(['set-option', '-w', '-t', wid, 'allow-rename', 'off'], run)
            return 'made'
    except Exception as e:
        return f"{type(e).__name__}: {e}"[:200]


# -- the follower ------------------------------------------------------------------------------

class Tail:
    """New lines of one file since the last read. A file that got shorter or was replaced (a
    rotation) is read from its start again; a missing file gives nothing."""

    def __init__(self, path, start_tail=TAIL_BYTES):
        self.path = Path(path)
        self.pos = None
        self.ino = None
        self.start_tail = start_tail
        self.rest = ''

    def read(self):
        try:
            st = self.path.stat()
        except OSError:
            return []
        size = st.st_size
        first = self.pos is None
        if first:
            self.pos = max(0, size - self.start_tail)
        elif size < self.pos or st.st_ino != self.ino:  # cut or replaced (rotated)
            self.pos, self.rest = 0, ''
        self.ino = st.st_ino
        if size == self.pos:
            return []
        try:
            with open(self.path, 'rb') as f:
                f.seek(self.pos)
                data = f.read(max(0, size - self.pos))
        except OSError:
            return []
        self.pos += len(data)
        text = self.rest + data.decode('utf-8', 'replace')
        lines = text.split('\n')
        self.rest = lines.pop()
        if first and self.pos - len(data) > 0 and lines:
            lines = lines[1:]  # the first line of a tail is cut
        return lines


class Follower:
    """The program of the window: one step prints what is new. step() is the unit that the
    tests drive; follow() calls it forever."""

    def __init__(self, out=print, now=time.time):
        from . import advance
        self.out = out
        self.now = now
        self.place = Tail(advance.CASCADE_LOG)
        self.run_log = None
        self.run = None
        self.said = None
        self.started = False

    def _clock(self):
        return time.strftime('%H:%M:%S', time.localtime(self.now()))

    def step(self):
        from . import stagingplace
        lines = [ln for ln in self.place.read() if 'place: ' in ln]
        if not self.started:
            lines = lines[-PLACE_LINES:]
            self.started = True
        for ln in lines:
            self.out(ln)
        place = stagingplace.load()
        run = current_run(place)
        log = (run or {}).get('log') or None
        if log != self.run_log:
            self.run_log = log
            self.run = Tail(log) if log else None
            if log:
                self.out(f"--- {self._clock()} local test run of #{run.get('pr')} on {str(run.get('head'))[:8]}: {log}")
        if self.run:
            for ln in self.run.read():
                self.out(ln)
        st = derive(place, run, None)
        key = (st['state'], st['text'], (run or {}).get('status'))
        if key != self.said:
            self.said = key
            extra = f" (local run {run.get('status')})" if run and run.get('status') not in (None, 'running') else ''
            self.out(f"=== {self._clock()} merge queue: {st['text']}{extra}"
                     + (' - idle, waiting for the next PR' if st['state'] == 'empty' else ''))


def follow(out=print, poll=None, sleep=time.sleep):
    """Run the follower forever. An error is printed and the loop goes on, so the window stays."""
    f = Follower(out=out)
    out(f"merge queue follower (tangentswarm #779): place lines and the local test run log, every {poll or POLL}s")
    while True:
        try:
            f.step()
        except Exception as e:
            out(f"follower error: {type(e).__name__}: {e}")
        sleep(poll or POLL)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python -m tangentswarm.mergequeue', description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('follow', help='print the place lines and the local run log, live (the window program)')
    sub.add_parser('ensure', help='make the merge-queue window when it is missing')
    sub.add_parser('status', help='print the status of the runner as JSON')
    a = ap.parse_args(argv)
    if a.cmd == 'follow':
        def out(s):
            print(s, flush=True)
        follow(out=out)
    elif a.cmd == 'ensure':
        print(ensure_window())
    else:
        import json
        print(json.dumps(status()))
    return 0


if __name__ == '__main__':
    sys.exit(main())
