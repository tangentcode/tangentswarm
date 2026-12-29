"""swarm-lock: the one global gate lock. A second caller exits at once with "busy".

Only one merge or gate operation may run at a time across the swarm: hr-gate --apply,
hr-gate --sweep, pending-promote and the work-merge step. Overlapping runs once waited
on each other for more than 10 minutes and used up the REST quota. So every one of
them takes this lock with a non-blocking flock; a caller that finds it held prints
"busy: <holder>" and exits EXIT_BUSY (75, EX_TEMPFAIL) without any API call. The next
event or pass tries again.

Contract (hr-gate and pending-promote implement the same one inline):
  lock file    $SWARM_GATE_LOCK (default ~/.cache/swarm-serial.lock);
               flock(LOCK_EX | LOCK_NB)
  holder note  <lock file>.holder: one line naming the holder, written after the lock
               is taken (only for the "busy" message; the flock is the truth)
  child runs   SWARM_SERIAL_HELD=1 (or the older HR_GATE_LOCK_HELD=1) in the
               environment: this process or a parent already holds the lock
  who locks    only a run that changes state (wants_lock): hr-gate --apply or --demote,
               pending-promote --apply. Never a dry run, a report (hr-gate --sweep alone),
               -h/--help, or a script that only loads hr-gate with runpy.

  queue        a caller that finds the lock busy does not give up: it writes its argv to
               QUEUE_DIR/<hash of argv>.json (one file per distinct command) and exits
               EXIT_BUSY with "queued". The swarm-promoted daemon owns the queue and runs
               each request under the lock, oldest first (drain). Only QUEUE_TOOLS may be
               queued; a request older than QUEUE_MAX_AGE is dropped.
               A request may carry a not-before time ("after", epoch seconds): the drain
               leaves it in the queue until then, and its age counts from then
               (tangentswarm #411: a rate-limited `swarm-advance --minbot` queues itself
               again for after the reset).
               tangentswarm #443: a drained run that ends EXIT_BUSY (75, EX_TEMPFAIL: the
               lock was busy or a GitHub rate limit hit) or that fails to run (a timeout, an
               OSError) is not dropped. The drain queues it again with backoff
               (RETRY_BASE s, doubled each try, at most RETRY_MAX s), up to RETRY_TRIES
               tries. A run that queued itself again keeps its own request.
               tangentswarm #520: while swarm-promoted pauses for a GitHub rate limit it still
               drains the due swarm-advance requests (a swarm-advance run that meets the limit
               exits EXIT_BUSY and is queued again); hr-gate and pending-promote requests
               wait for the end of the pause.
               tangentswarm #754 (platform #1144 sat 4 h after its queued MinBot check was
               lost): the drain claims a request (renames it to <key>.claim-<pid>) and does
               not delete it before the run. The claim is removed only after the run ended
               and any retry was queued. A claim whose drainer is gone (a daemon stop or
               restart, a crash), or that is older than CLAIM_MAX_AGE, is put back in the
               queue by the next drain (recover); an unexpected error in the run puts it back
               at once. A child killed by a signal (rc < 0) is queued again like a tempfail.
               Every dropped, given-up or recovered request is also an events DB row of kind
               'gate-queue' (lost), so it can be read after the journal is gone.

               tangentswarm #967: the board passes and Ready sweeps that follow each other in the
               queue run in ONE process (run_batch: `swarm-advance --batch DIR`). Each request
               keeps its own claim, exit code and retry, so one board that fails, or a process
               that dies, never drops another board. A retry runs alone.

  waiting      to wait for the lock, use swarm-lock --wait SECONDS (flock). Never a
               `until ! pgrep -f pending-promote` loop: -f matches the loop's own command
               line, so it waits forever, and a gap between two runs is not a free lock.

    swarm-lock -n work-merge -- git -C WORKTREE push origin HEAD:work
    swarm-lock --wait 600 -n check -- CMD    wait up to 600 s for the lock, then run CMD
    swarm-lock --wait 600                    wait until the lock is free, then exit 0
    swarm-lock --status
    swarm-lock --queued
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

LOCK = Path(os.environ.get('SWARM_GATE_LOCK', str(Path.home() / '.cache' / 'swarm-serial.lock')))
EXIT_BUSY = 75
QUEUE_DIR = Path(os.environ.get('SWARM_GATE_QUEUE', str(Path.home() / '.cache' / 'swarm-gate-queue')))
QUEUE_TOOLS = ('hr-gate', 'pending-promote', 'swarm-advance')
QUEUE_MAX_AGE = int(os.environ.get('SWARM_GATE_QUEUE_MAX_AGE', '1800'))
HELD_ENV = 'SWARM_SERIAL_HELD'
RETRY_BASE = int(os.environ.get('SWARM_GATE_RETRY_BASE', '30'))  # s before the first retry (#443)
RETRY_MAX = int(os.environ.get('SWARM_GATE_RETRY_MAX', '900'))  # s: the longest backoff
RETRY_TRIES = int(os.environ.get('SWARM_GATE_RETRY_TRIES', '8'))  # retries before the drain gives up
# #754: a claim older than this is stale even when its pid is alive (pid reuse): the run
# timeout of run_held (1800 s) plus slack
CLAIM_MAX_AGE = int(os.environ.get('SWARM_GATE_CLAIM_MAX_AGE', '2100'))
CLAIM = '.claim-'
OLD_HELD_ENV = 'HR_GATE_LOCK_HELD'


def detached_env(env, prefixes=('SWARM_', 'TANGENTSWARM_')):
    """The settings a detached unit (systemd-run --setenv) gets from its caller: every var
    with one of the prefixes, but never a lock-held marker. The unit runs on its own after
    the caller ends, so it holds no lock (Codex on PR #229)."""
    return {k: v for k, v in env.items() if k.startswith(prefixes) and k not in (HELD_ENV, OLD_HELD_ENV)}


def already_held(env):
    return env.get(HELD_ENV) == '1' or bool(env.get(OLD_HELD_ENV))


NO_LOCK_FLAGS = ('-h', '--help', '--dry-run')
MUTATING = {'hr-gate': ('--apply', '--demote'), 'pending-promote': ('--apply',)}


def wants_lock(tool, argv):
    """True if `tool argv...` changes state and so must hold the serial lock."""
    args = list(argv)
    return (any(a in MUTATING.get(tool, ()) for a in args)
            and not any(a in NO_LOCK_FLAGS for a in args))


class Busy(Exception):
    pass


def holder_path(lock=None):
    lock = lock or LOCK
    return lock.with_name(lock.name + '.holder')


def holder(lock=None):
    try:
        return holder_path(lock).read_text().strip() or 'unknown holder'
    except OSError:
        return 'unknown holder'


def _take(f, wait, sleep=time.sleep, clock=time.monotonic):
    """flock(LOCK_EX) on f, trying for up to `wait` seconds (0: one try). True if taken."""
    end = clock() + wait
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if clock() >= end:
                return False
            sleep(min(1.0, max(0.05, end - clock())))


@contextlib.contextmanager
def gate_lock(name, lock=None, env=os.environ, wait=0):
    """Hold the global gate lock for the block, or raise Busy (at once, or after `wait`
    seconds). Re-entrant via HELD_ENV."""
    lock = lock or LOCK
    if already_held(env):
        yield
        return
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, 'a') as f:
        if not _take(f, wait):
            raise Busy(holder(lock))
        mine = f"{name} pid {os.getpid()} since {datetime.now().isoformat(timespec='seconds')}\n"
        holder_path(lock).write_text(mine)
        try:
            yield
        finally:
            try:  # a stale note would name us as the holder of someone else's lock
                if holder_path(lock).read_text() == mine:
                    holder_path(lock).unlink()
            except OSError:
                pass
            fcntl.flock(f, fcntl.LOCK_UN)


def is_busy(lock=None):
    lock = lock or LOCK
    if not lock.exists():
        return False
    with open(lock, 'a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
        return False


# ---------------------------------------------------------------------------
# the request queue (the daemon drains it; callers never "busy, give up")

def queue_key(argv):
    return hashlib.sha1('\0'.join(argv).encode()).hexdigest()[:16]


def enqueue(argv, by='', qdir=None, now=None, after=None, tries=0):
    """Queue argv to run under the lock. One file per distinct argv; returns its path.
    after: run it no earlier than this epoch time (None: at the next drain). tries: how many
    times the drain already ran it and queued it again (#443). A request for the same argv
    that is already queued is kept as it is."""
    qdir = qdir or QUEUE_DIR
    if os.path.basename(argv[0]) not in QUEUE_TOOLS:
        raise ValueError(f"only {', '.join(QUEUE_TOOLS)} may be queued, not {argv[0]}")
    qdir.mkdir(parents=True, exist_ok=True)
    path = qdir / f"{queue_key(argv)}.json"
    if not path.exists():
        req = dict(argv=list(argv), at=time.time() if now is None else now, by=by)
        if after is not None:
            req['after'] = float(after)
        if tries:
            req['tries'] = int(tries)
        # one temp file per writer, and a no-clobber publication (Codex on PR #444): link()
        # fails when the request exists, so a request queued by another caller between our
        # look and our publication is kept, never overwritten
        tmp = path.with_name(f"{path.stem}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(req))
            os.link(tmp, path)
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
    return path


def not_before(req):
    """The epoch time before which request req must not run (0: none)."""
    try:
        return float(req.get('after') or 0)
    except (TypeError, ValueError):
        return 0.0


def queued(qdir=None, now=None):
    """[(path, request)] oldest first. Unreadable files are skipped. With now: only the
    requests that are due (no not-before time after now)."""
    qdir = qdir or QUEUE_DIR
    out = []
    for path in qdir.glob('*.json') if qdir.exists() else []:
        try:
            req = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(req, dict) or (now is not None and not_before(req) > now):
            continue
        out.append((path, req))
    return sorted(out, key=lambda pr: pr[1].get('at', 0))


def lost(say, action, note):
    """tangentswarm #754: say a dropped, given-up or recovered queue request, and keep it as an
    events DB row (kind 'gate-queue'), so it can be read after the daemon's journal is gone.
    Never raises."""
    say(f"queue: {note}")
    try:
        from . import eventdb
        eventdb.log_event('gate-queue', source='swarm-promoted', action=action, notes=[note[:300]])
    except Exception:
        pass


def claim_path(path, pid=None):
    return path.with_name(f"{path.stem}{CLAIM}{os.getpid() if pid is None else pid}")


def _claim_pid(path):
    try:
        return int(path.name.rsplit(CLAIM, 1)[1])
    except (IndexError, ValueError):
        return None


def pid_alive(pid):
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def put_back(claim, say, why, qdir=None, count=True):
    """#754: return the claimed request in file `claim` to the queue, due now (its age counts
    from now), and remove the claim. count: the interrupted run counts as one try (RETRY_TRIES), so a run that kills its
    drainer each time is not run for ever. A request for the same argv that was queued since
    is kept as it is (it runs the same command). Returns a note."""
    qdir = qdir or claim.parent
    try:
        req = json.loads(claim.read_text())
    except (OSError, ValueError):
        req = None
    if not isinstance(req, dict) or not req.get('argv'):
        claim.unlink(missing_ok=True)
        note = f"dropped an unreadable claimed request {claim.name} ({why})"
        lost(say, 'dropped', note)
        return note
    argv = list(req['argv'])
    tries = int(req.get('tries') or 0) + (1 if count else 0)
    if tries > RETRY_TRIES:
        claim.unlink(missing_ok=True)
        note = f"gave up on {' '.join(argv)} after {RETRY_TRIES} retries ({why})"
        lost(say, 'gave up', note)
        return note
    path = qdir / f"{queue_key(argv)}.json"
    try:
        if path.exists():
            note = f"{' '.join(argv)} is queued again already ({why})"
        else:
            # its age counts from now: it did not wait too long, its run was cut off
            enqueue(argv, by=req.get('by') or '', qdir=qdir, now=time.time(), tries=tries)
            note = f"put back {' '.join(argv)} (retry {tries} of {RETRY_TRIES}; {why})"
    except (OSError, ValueError) as e:
        note = f"{' '.join(argv)} NOT put back ({e}; {why})"
        lost(say, 'lost', note)
        return note  # the claim stays: the next recover tries again
    claim.unlink(missing_ok=True)
    lost(say, 'recovered', note)
    return note


def stale_claims(qdir=None, now=None, alive=None):
    """#754: [(claim file, why)] of the claimed requests whose drainer is gone (no live pid) or
    whose claim is older than CLAIM_MAX_AGE. A young claim of a live drainer is not stale: it
    may still run (the caller holds the lock, so this only guards pid reuse and a second
    process with HELD_ENV). The daemon drains when there is one, also with no queued request."""
    qdir = qdir or QUEUE_DIR
    now = time.time() if now is None else now
    alive = alive or pid_alive
    out = []
    for claim in sorted(qdir.glob(f'*{CLAIM}*')) if qdir.exists() else []:
        pid = _claim_pid(claim)
        try:
            age = now - claim.stat().st_mtime
        except OSError:
            continue  # another drainer put it back
        if pid is not None and age <= CLAIM_MAX_AGE and alive(pid):
            continue
        out.append((claim, f"its drainer pid {pid} is gone" if pid is None or not alive(pid)
                    else f"claimed {int(age)}s ago by pid {pid}"))
    return out


def recover(say, qdir=None, now=None, alive=None):
    """#754: put back in the queue each stale claimed request (stale_claims). Returns the notes."""
    qdir = qdir or QUEUE_DIR
    return [put_back(claim, say, why, qdir=qdir) for claim, why in stale_claims(qdir, now, alive)]


BATCH_FLAGS = ('--promote-board', '--ready-sweep')


def batchable(req):
    """#967: True for a first run of a per-board swarm-advance request. A retry runs alone: a board
    that hangs or kills its process does not take the others with it again."""
    argv = req.get('argv') or []
    return len(argv) > 1 and os.path.basename(argv[0]) == 'swarm-advance' and argv[1] in BATCH_FLAGS \
        and not req.get('tries')


def ripe(since, now, qdir=None):
    """#967: True when the not-before time of a queued request came after since, up to now."""
    return any(since < not_before(req) <= now for _, req in queued(qdir))


def drain(run, say, qdir=None, now=None, max_age=None, clock=None, only=None, batch=None):
    """Run every queued request that is due (the caller holds the lock). tangentswarm #754:
    each request is first claimed (renamed to <key>.claim-<pid>), not deleted, so a request
    queued again during the run waits for the next drain, and a run that never ends (the
    daemon stops, the drainer dies) leaves the claim for recover, which the next drain runs
    first. The claim is removed after the run and any retry. Returns [(argv, rc)].
    A request older than max_age, or not for QUEUE_TOOLS, is dropped (and logged, lost).
    A request with a not-before time stays queued until then; its age counts from then.
    clock: the time after a run (default: time.time, or now when now is given); a retry's
    backoff counts from the end of the failed run (Codex on PR #444). only(argv): when given,
    a request it refuses is not touched and stays queued (tangentswarm #520: the drain in a
    rate-limit pause runs only the tools that keep their own request on a limit). batch(argvs):
    runs the batchable requests that follow each other in one process and returns their exit
    codes (None: no result, tried again); without it each request runs alone (#967)."""
    clock = clock or (time.time if now is None else (lambda: now))
    now = time.time() if now is None else now
    max_age = QUEUE_MAX_AGE if max_age is None else max_age
    qdir = qdir or QUEUE_DIR
    recover(say, qdir, now=time.time())  # claims carry a real mtime: compare with the real clock
    done = []

    def take(path, req):
        """Claim one request: (argv, req, claim, age), or None when it does not run now."""
        argv = req.get('argv') or []
        if only is not None and argv and not only(argv):
            return None
        claim = claim_path(path)
        try:
            os.rename(path, claim)
        except OSError:
            return None  # another drainer took it
        if not argv or os.path.basename(argv[0]) not in QUEUE_TOOLS:
            claim.unlink(missing_ok=True)
            lost(say, 'dropped', f"dropped a request that is not for {', '.join(QUEUE_TOOLS)}: {argv[:1]}")
            return None
        age = now - max(req.get('at', now), not_before(req) or req.get('at', now))
        if age > max_age:
            claim.unlink(missing_ok=True)
            lost(say, 'dropped', f"dropped {' '.join(argv)} (queued {int(age)}s ago by {req.get('by') or '?'})")
            return None
        return argv, req, claim, age

    todo = queued(qdir, now=now)
    while todo:
        got = take(*todo.pop(0))
        if got is None:
            continue
        group = [got]
        while batch and batchable(got[1]) and todo and batchable(todo[0][1]):
            more = take(*todo.pop(0))
            if more is not None:
                group.append(more)
        names = ', '.join(' '.join(argv) for argv, *_ in group)
        try:
            try:
                rcs = [run(got[0])] if len(group) == 1 else list(batch([argv for argv, *_ in group]))
            except (subprocess.TimeoutExpired, OSError) as e:  # #443: a failed run is not a drop
                rcs = [None] * len(group)
                say(f"queue: {names} did not finish: {type(e).__name__}: {str(e)[:160]}")
        except BaseException as e:  # #754: an unexpected error (or a stop) puts each request back
            for _, _, claim, _ in group:
                put_back(claim, say, f"the run raised {type(e).__name__}", qdir=qdir)
            raise
        for (argv, req, claim, age), rc in zip(group, rcs):
            say(f"queue: ran {' '.join(argv)} (queued {int(age)}s ago by {req.get('by') or '?'}): rc={rc}")
            if rc is None or rc == EXIT_BUSY or rc < 0:  # #754: rc < 0: the child was killed
                note = requeue(argv, req, max(now, clock()), qdir)
                if note.startswith('gave up') or ' NOT ' in note:
                    lost(say, 'gave up' if note.startswith('gave up') else 'lost', note)
                else:
                    say('queue: ' + note)
            claim.unlink(missing_ok=True)
            done.append((argv, rc))
    return done


def backoff(tries):
    """Seconds to wait before retry number tries (1, 2, ...): RETRY_BASE, doubled each try,
    at most RETRY_MAX."""
    return min(RETRY_MAX, RETRY_BASE * 2 ** max(0, tries - 1))


def requeue(argv, req, now, qdir=None):
    """tangentswarm #443: queue a drained request again after a tempfail (the lock was busy, a
    rate limit hit, the run failed), with backoff, instead of dropping it. A run that queued
    itself again (#411: due after the rate-limit reset) keeps its own request. Returns a note."""
    tries = int(req.get('tries') or 0) + 1
    if tries > RETRY_TRIES:
        return f"gave up on {' '.join(argv)} after {RETRY_TRIES} retries"
    path = (qdir or QUEUE_DIR) / f"{queue_key(argv)}.json"
    if path.exists():
        return f"{' '.join(argv)} queued itself again"
    after = now + backoff(tries)
    try:
        enqueue(argv, by=req.get('by') or '', qdir=qdir, now=req.get('at', now), after=after, tries=tries)
    except (OSError, ValueError) as e:
        return f"{' '.join(argv)} NOT queued again ({e})"
    return f"{' '.join(argv)} queued again (retry {tries} of {RETRY_TRIES}, in {int(after - now)}s)"


def run_held(argv, timeout=1800):
    """Run argv as a child of the lock holder (it must not lock or queue again)."""
    env = dict(os.environ, **{HELD_ENV: '1', OLD_HELD_ENV: '1'})
    return subprocess.run(argv, env=env, timeout=timeout).returncode


# the ~/bin/swarm-advance wrapper sets the start limits from its arguments while this file exists
# (Project 6 runs pass through the hold), so each request then needs its own process
START_HOLD = Path(os.environ.get('SWARM_START_HOLD',
                                 str(Path.home() / '.config' / 'tangentswarm' / 'platform-start.hold')))
BATCH_IN, BATCH_OUT = 'requests.json', 'results'


def run_batch(argvs):
    """#967: run the swarm-advance requests argvs in one child process. Returns their exit codes in
    order. The child writes each code as its request ends, so when it dies or times out the
    requests that ended keep their code, and the others get None (the drain tries them again)."""
    if START_HOLD.exists():
        out = []
        for argv in argvs:
            try:
                out.append(run_held(argv))
            except (subprocess.TimeoutExpired, OSError):
                out.append(None)
        return out
    with tempfile.TemporaryDirectory(prefix='swarm-batch-') as d:
        (Path(d) / BATCH_IN).write_text(json.dumps([list(argv[1:]) for argv in argvs]))
        try:
            run_held([argvs[0][0], '--batch', d])
        except (subprocess.TimeoutExpired, OSError):
            pass
        rcs = [None] * len(argvs)
        try:
            lines = (Path(d) / BATCH_OUT).read_text().splitlines()
        except OSError:
            lines = []
        for line in lines:
            i, rc = line.split()
            rcs[int(i)] = int(rc)
        return rcs


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-lock', description=__doc__.split('\n', 1)[0])
    ap.add_argument('-n', '--name', default='swarm-lock', help='holder name shown to a busy caller')
    ap.add_argument('--status', action='store_true', help='print busy or free, and the holder')
    ap.add_argument('--queued', action='store_true', help='list queued requests')
    ap.add_argument('--wait', type=float, default=0, metavar='SECONDS',
                    help='wait up to SECONDS for the lock (flock; use this, not a pgrep loop)')
    ap.add_argument('cmd', nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    if a.status:
        busy = is_busy()
        print(f"busy: {holder()}" if busy else 'free')
        return EXIT_BUSY if busy else 0
    if a.queued:
        for _, req in queued():
            print(f"{int(time.time() - req.get('at', 0))}s\t{req.get('by') or '?'}\t{' '.join(req.get('argv') or [])}")
        for claim in sorted(QUEUE_DIR.glob(f'*{CLAIM}*')) if QUEUE_DIR.exists() else []:  # #754
            try:
                req = json.loads(claim.read_text())
            except (OSError, ValueError):
                continue
            print(f"running\tpid {_claim_pid(claim)}\t{' '.join(req.get('argv') or [])}")
        return 0
    cmd = a.cmd[1:] if a.cmd[:1] == ['--'] else a.cmd
    if not cmd and a.wait:
        try:
            with gate_lock(f"{a.name} (waiter)", wait=a.wait):
                return 0  # the lock was free; released at once
        except Busy as e:
            print(f"busy after {a.wait:g}s: {e}")
            return EXIT_BUSY
    if not cmd:
        ap.error('give a command after --')
    try:
        with gate_lock(f"{a.name} ({' '.join(cmd)[:80]})", wait=a.wait):
            env = dict(os.environ, **{HELD_ENV: '1', OLD_HELD_ENV: '1'})
            return subprocess.run(cmd, env=env).returncode
    except Busy as e:
        print(f"busy: {e}")
        return EXIT_BUSY


if __name__ == '__main__':
    sys.exit(main())
