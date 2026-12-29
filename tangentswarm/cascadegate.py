"""tangentswarm #967: when a queued cascade runs, and when it is skipped.

Debounce. A cascade request waits debounce() s in the gate queue (its not-before time). The first
request sets that time, and gatelock.enqueue keeps a request that is there already, so the window
is fixed: later events join it and never move it. The drain claims (renames) the request before
the run, so an event during a cascade makes a new request with its own window.

Skip. Each cascade that ran to its end with no failed step writes a record (PATH): the newest
events DB id, the board cache content and the staging .deploy-sha values, all read BEFORE the
cascade started. A QUIET request (the Merging place backstop, a .deploy-sha look: see
advance.flag_rerun) is skipped, with no process, while all three are unchanged and the record is
younger than FALLBACK s. Every other request has a cause that the three do not show (a webhook
delivery that is still handled, a local test run, a Cancel, a waiter, main, a rate limit that is
over), so it always runs. A pass that failed, was limited or skipped a step leaves no record.
What cannot be read counts as changed.
"""
import hashlib
import json
import os
import threading
import time
from pathlib import Path

WINDOW_MIN, WINDOW_MAX = 10.0, 30.0
WINDOW = float(os.environ.get('SWARM_CASCADE_DEBOUNCE', '20'))
# s: a quiet request runs again after this, also with nothing new: the timeouts of the place and
# missed events. A bit less than two place backstops (stagingplace.EVERY), so the second one runs.
FALLBACK = float(os.environ.get('SWARM_CASCADE_FALLBACK', '540'))
PATH = Path(os.environ.get('SWARM_CASCADE_DONE',
                           str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'cascade-done.json')))
# events DB rows that only log what a pass or a command did: no state of their own
LOG_EVENTS = ('cascade', 'merge-clock', 'command', 'board-sync', 'gate-queue')


def debounce():
    """The window in s, always 10 to 30."""
    return min(WINDOW_MAX, max(WINDOW_MIN, WINDOW))


def board_version(path=None):
    """A hash of what the board cache says (not of when it was read), or None."""
    from . import boardcache
    d = boardcache._load(path or boardcache.PATH)
    if d is None:
        return None
    what = [d.get('prs'), d.get('issues'), bool(d.get('dirty')), bool(d.get('stale'))]
    return hashlib.sha1(json.dumps(what, sort_keys=True).encode()).hexdigest()


def deploy_state(sites):
    """[[site key, .deploy-sha]] of hr-gate's SITES (file reads only), or None."""
    if not sites:
        return None
    out = []
    for k, (_, shafile, *_rest) in sorted(sites.items()):
        try:
            out.append([k, Path(shafile).read_text().strip()])
        except OSError:
            out.append([k, None])
    return out


def mark(sites, now=None):
    """The state before a cascade. The event id is read first: a later event is then always new."""
    from . import eventdb
    try:
        eid = eventdb.store().max_id()
    except Exception:
        eid = None
    return dict(at=time.time() if now is None else now, event=eid, board=board_version(),
                deploy=deploy_state(sites))


def clear():
    PATH.unlink(missing_ok=True)


def save(rec):
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_name(f'{PATH.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    tmp.write_text(json.dumps(rec))
    os.replace(tmp, PATH)


def run_recorded(cascade):
    """Run a Cascade and record it only when it ended with no failed step. The old record goes
    first, so a pass that raises or is killed leaves none."""
    g = cascade.g
    clear()
    rec = mark(g.get('SITES') if hasattr(g, 'get') else None)
    rc = cascade.run()
    if rc == 0 and not cascade.missed:
        from . import limitq
        if not limitq.pending():
            try:
                save(rec)
            except OSError:
                pass  # no record: the next quiet request runs
    return rc


def changed(sites, now=None):
    """Why a quiet cascade must run now, or None: nothing changed since the recorded one."""
    now = time.time() if now is None else now
    try:
        rec = json.loads(PATH.read_text())
        at, eid = float(rec['at']), int(rec['event'])
        board, deploy = rec['board'], rec['deploy']
    except (OSError, ValueError, KeyError, TypeError):
        return 'no complete cascade is recorded'
    if not 0 <= now - at < FALLBACK:
        return 'the periodic fallback is due'
    if deploy is None or deploy_state(sites) != deploy:
        return 'the staging deploy state changed'
    if board is None or board_version() != board:
        return 'the board cache changed'
    from . import eventdb
    try:
        if eventdb.store().newer(eid, LOG_EVENTS):
            return 'a new event came'
    except Exception as e:
        return f'the events DB was not read ({type(e).__name__})'
    return None


def is_cascade(argv):
    return os.path.basename(argv[0]) == 'swarm-advance' and '--cascade' in argv[1:]


def skip(sites, now=None, flag=None):
    """Why the queued cascade needs no process, or None (run it). With no rerun flag an earlier
    cascade took the request. A quiet flag is taken away before the look, so a request that comes
    during the look writes a new flag; it is put back unless the cascade is skipped."""
    from . import advance
    flag = flag or advance.RERUN
    try:
        text = flag.read_text()
    except FileNotFoundError:
        return 'no rerun flag: an earlier cascade did it'
    except OSError:
        return None
    if not text.startswith(advance.QUIET):
        return None
    taken = flag.with_name(f'{flag.name}.{os.getpid()}.{threading.get_ident()}.taken')
    try:
        os.rename(flag, taken)
    except OSError:
        return None
    why = 'not looked at'
    try:
        if taken.read_text().startswith(advance.QUIET):  # else a real request replaced it
            why = changed(sites, now)
    finally:
        if why is not None:
            advance.flag_rerun(flag, by='put back: ' + why)
        taken.unlink(missing_ok=True)
    return None if why else 'nothing changed since the last complete cascade'
