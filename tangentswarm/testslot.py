"""test-slot: bound targeted tests and every headless/browser/screenshot command on the host.

    test-slot COMMAND [ARG ...]

It lived in ~/bin/test-slot until tangentswarm #405; bin/test-slot runs this module. Full
suites belong in GitHub Actions. TEST_SLOTS overrides the default 1 (was 2 until 2026-11-08
overnight memory thrash); use the same limit across workers.

Every job runs in its own transient systemd scope with a hard memory cap (TEST_SLOT_MEMMAX,
default 2G, no swap), low CPU/IO weight, nice 10 and idle IO class, so a runaway run is
OOM-killed inside its own cgroup instead of taking the host down (methodology #217). If the
user bus/scope is unusable, a /proc RSS watchdog enforces the same cap. Exit status and stdio
pass through unchanged.

tangentswarm #405 (a finished screenshot job left its dev servers running and held the one
slot for 7.5 hours):
  1. When the main command exits, its whole job is killed (systemctl --user stop of the scope,
     then every process that carries the job's TEST_SLOT_LEASE tag, which catches servers that
     daemonized), and then the slot is released.
  2. A lease has a hard max runtime (TEST_SLOT_MAX_SECONDS, default 1800). At the max the job is
     killed, the slot is released, and the owning worker is told on stderr; the exit status is
     124 (as timeout(1)).
  3. Each lease is recorded in SLOT_DIR/slot-N.lease (pid, unit, tmux pane, start, max). The
     watchdog (swarm-watch, sweep) releases a lease older than its max whose owner pane is gone,
     and removes a lease file whose slot no process holds.
  4. The sanity check (rule test-slot, findings) reports a lease held longer than its max, or
     held by a job whose owner pane is gone.

tangentswarm #737: when TEST_SLOT_STATE_FILE names a file, test-slot appends one JSON line to it
when it starts to wait for a slot ({"ev": "wait", "id", "pid", "t"}) and one when it holds the
slot ({"ev": "acquired", "id", "pid", "t"}). A caller (the local Staging runner) reads the exact
wait and run times from it, without reading stderr. A write that fails is ignored.

tangentswarm #738 (Staging waited up to 19 min for the slot behind worker jobs):
  5. Priority. TEST_SLOT_PRIORITY=high (the local Staging runner, localtests.py) marks a waiter
     as Staging. While it waits it keeps a priority hold: SLOT_DIR/priority-ID.want, locked with
     flock for as long as the hold lives, so a crashed holder leaves an unlocked file that the
     next reader removes. A normal waiter takes a slot only when more slots are free than there
     are uncovered holds, so Staging gets the next released slot instead of a blind poll race.
  6. A caller (localtests.run_once) can keep one hold across many test-slot runs and pass its
     id in TEST_SLOT_HOLD. A job that runs with that id records it in its lease: a hold whose
     job holds a slot is covered and does not block the other slots. Between two runs the hold
     is uncovered, so a worker cannot take the slot from Staging between its groups.
  7. Wait diagnostics. A caller that waits longer than TEST_SLOT_WAIT_LOG seconds (default 5)
     logs each lease that holds a slot (pid or pane, command, age) and the priority holds it
     yields to, again every minute, and the total wait when it gets a slot. The lease records
     the wait in 'waited'.
  8. Slot count (measured on tcode, 2026-12-20): 7.7G RAM, 4 CPUs, 4G swap with 2G in use.
     swarm-workers.slice has MemoryMax 6.5G, the workers use about 3.1G of it (peak 5.6G).
     A second slot at TEST_SLOT_MEMMAX 2G (4G of tests on top of 3.1G of workers) goes past the
     slice max and brings back the methodology #217 OOM thrash; a smaller cap fails vitest and
     mna. So TEST_SLOTS stays 1 and there is no dedicated Staging slot: priority (5, 6) gives
     Staging the slot instead.
"""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid

SLICE = "swarm-workers.slice"
SIZE_UNITS = {"": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40}
DEFAULT_MAX = 1800
TAG = "TEST_SLOT_LEASE"
EXPIRED = 124
STATE_FILE_ENV = "TEST_SLOT_STATE_FILE"
PRIORITY_ENV = "TEST_SLOT_PRIORITY"  # 'high': a Staging waiter (#738)
HOLD_ENV = "TEST_SLOT_HOLD"  # the id of a priority hold that a caller keeps across runs
DEFAULT_WAIT_LOG = 5
WAIT_LOG_REPEAT = 60
POLL = 0.1
PRIORITY_POLL = 0.02
STALE_TMP = 60  # seconds before a leftover .priority-*.tmp file is removed


def slot_dir():
    """The lock and lease directory (read at call time, so a test HOME is used)."""
    return Path.home() / ".cache" / "test-slot"


def max_seconds(env=None):
    """TEST_SLOT_MAX_SECONDS: the hard max runtime of one lease. Raises ValueError."""
    env = os.environ if env is None else env
    value = int(env.get("TEST_SLOT_MAX_SECONDS", str(DEFAULT_MAX)))
    if value < 1:
        raise ValueError("not positive")
    return value


def wait_log_seconds(env=None):
    """TEST_SLOT_WAIT_LOG: log the slot holders after this many seconds of wait. Raises ValueError."""
    env = os.environ if env is None else env
    value = float(env.get("TEST_SLOT_WAIT_LOG", str(DEFAULT_WAIT_LOG)))
    if value < 0:
        raise ValueError("negative")
    return value


def parse_size(text):
    """'2G' / '1536M' / '2147483648' -> bytes. Raises ValueError."""
    text = text.strip().upper().rstrip("B")
    unit = text[-1:] if text[-1:] in SIZE_UNITS and text[-1:] != "" else ""
    number = text[:-1] if unit else text
    value = int(float(number) * SIZE_UNITS[unit])
    if value < 64 << 20:
        raise ValueError("too small")
    return value


def vitest_limits(command):
    """Limit Vitest's internal pool as well as the host-wide slot count."""
    command = list(command)
    binary = Path(command[0]).name if command else ""
    index = None
    if binary == "vitest":
        index = 0
    elif binary == "npx":
        # Options before the package name belong to npx, not Vitest.
        i = 1
        while i < len(command):
            arg = command[i]
            if arg in ("-p", "--package", "--userconfig", "--cache"):
                i += 2
                continue
            if arg in ("-c", "--call"):
                break  # a shell string is not a direct Vitest invocation
            if arg == "--" or arg.startswith("-"):
                i += 1
                continue
            if arg == "vitest" or arg.startswith("vitest@"):
                index = i
            break
    if index is None:
        return command
    args = command[index + 1:]
    extra = []
    if not any(arg == "--maxWorkers" or arg.startswith("--maxWorkers=") for arg in args):
        extra.append("--maxWorkers=1")
    if not any(arg in ("--no-file-parallelism", "--fileParallelism=false", "--file-parallelism=false") for arg in args):
        extra.append("--no-file-parallelism")
    # Put options before a Vitest argument separator, if present.
    pos = next((i for i in range(index + 1, len(command)) if command[i] == "--"), len(command))
    command[pos:pos] = extra
    return command


def user_bus_ok(env):
    """True if a user systemd manager answers on its bus (cheap socket probe)."""
    runtime = env.get("XDG_RUNTIME_DIR", "")
    if not shutil.which("systemd-run", path=env.get("PATH")):
        return False
    sock = socket.socket(socket.AF_UNIX)
    sock.settimeout(1)
    try:
        sock.connect(os.path.join(runtime, "bus"))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def scope_works(env, memmax):
    """Probe once that a capped scope can really be created (controllers delegated, bus usable)."""
    try:
        r = subprocess.run(["systemd-run", "--user", "--quiet", "--scope", f"--slice={SLICE}",
                            "-p", f"MemoryMax={memmax}", "-p", "MemorySwapMax=0", "--", "true"],
                           env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=15)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def cgroup_dir(pid, unit):
    """Cgroup v2 directory of pid if it is inside the named scope, else None."""
    try:
        for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines():
            rel = line.split(":", 2)[2]
            if unit in rel:
                return Path("/sys/fs/cgroup") / rel.lstrip("/")
    except (OSError, IndexError):
        pass
    return None


def oom_count(cg):
    try:
        counts = dict(l.split() for l in (cg / "memory.events").read_text().splitlines())
        return int(counts.get("oom_kill", 0)) + int(counts.get("oom_group_kill", 0))
    except (OSError, ValueError):
        return 0


def tree_rss(root):
    """Sum RSS bytes of root and all its descendants via /proc (fallback watchdog)."""
    children, rss = {}, {}
    page = os.sysconf("SC_PAGE_SIZE")
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            fields = Path(f"/proc/{entry}/stat").read_text().rsplit(")", 1)[1].split()
            children.setdefault(int(fields[1]), []).append(int(entry))
            rss[int(entry)] = int(Path(f"/proc/{entry}/statm").read_text().split()[1]) * page
        except (OSError, IndexError, ValueError):
            continue
    total, stack, seen = 0, [root], set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        total += rss.get(pid, 0)
        stack.extend(children.get(pid, []))
    return total, seen


# -- killing a job ----------------------------------------------------------------------------

def tagged(unit, proc=Path("/proc"), tag=TAG):
    """The pids whose environment carries TEST_SLOT_LEASE=unit: the job's processes, also the
    ones that daemonized and left its process tree (#405). tag names another variable: the
    local Staging runner tags its own runs (tangentswarm #763)."""
    want = f"{tag}={unit}".encode()
    me = os.getpid()
    out = []
    for d in proc.iterdir() if proc.is_dir() else ():
        if not d.name.isdigit() or int(d.name) == me:
            continue
        try:
            if want in (d / "environ").read_bytes().split(b"\0"):
                out.append(int(d.name))
        except OSError:
            continue
    return out


def kill_job(unit, use_scope, env=None, proc=Path("/proc"), run=subprocess.run, signal_fn=os.kill,
             sleep=time.sleep, grace=2.0, rounds=20, tag=TAG, find=None):
    """Kill every process of one job: stop its scope, then TERM and KILL each tagged process.
    The tagged processes are read again on each round, so a child that a TERM handler or a
    supervisor starts during the shutdown is killed too (Codex on PR #417). Returns the tagged
    pids that were signalled. tag: the variable that marks the job (tagged()); find: a function
    that lists the job's pids instead of tagged() (tangentswarm #763)."""
    find = find or (lambda: tagged(unit, proc, tag))
    if use_scope:
        try:
            run(["systemctl", "--user", "stop", f"{unit}.scope"], env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            pass
    sent = set()
    waited = 0.0
    while True:
        pids = find()
        if not pids or waited >= grace:
            break
        for pid in pids:
            if pid not in sent:
                sent.add(pid)
                try:
                    signal_fn(pid, signal.SIGTERM)
                except OSError:
                    pass
        sleep(0.1)
        waited += 0.1
    for _ in range(rounds):
        pids = find()
        if not pids:
            break
        for pid in pids:
            sent.add(pid)
            try:
                signal_fn(pid, signal.SIGKILL)
            except OSError:
                pass
        sleep(0.05)
    return sorted(sent)


# -- leases -----------------------------------------------------------------------------------

def lease_path(cache, slot):
    return Path(cache) / f"slot-{slot}.lease"


@contextlib.contextmanager
def leases_locked(cache):
    """One lock for every read-modify-write of the lease files (the wrapper and the sweep)."""
    with open(Path(cache) / "leases.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _read(path):
    try:
        d = json.loads(Path(path).read_text())
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _write(path, lease):
    """Write one lease file atomically; the caller holds leases.lock."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(lease))
    os.replace(tmp, path)


def write_lease(cache, lease):
    with leases_locked(cache):
        _write(lease_path(cache, lease["slot"]), lease)


def drop_lease(cache, slot, unit):
    """Remove the lease file of slot if it is still the lease of unit (a newer lease stays)."""
    path = lease_path(cache, slot)
    with leases_locked(cache):
        d = _read(path)
        if d is not None and d.get("unit") == unit:
            path.unlink(missing_ok=True)


def lock_keys(cache):
    """{slot: 'maj:min:inode'} of the slot lock files, as /proc/locks names them."""
    out = {}
    for f in Path(cache).glob("slot-*.lock"):
        try:
            st = f.stat()
            out[int(f.name[5:-5])] = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
        except (OSError, ValueError):
            continue
    return out


def held_slots(cache, locks=None):
    """The slot numbers whose lock some process holds now (read from /proc/locks)."""
    if locks is None:
        locks = Path("/proc/locks").read_text()
    held = set()
    for line in locks.splitlines():
        parts = line.replace("->", " ").split()
        if len(parts) >= 6:
            held.add(parts[5])
    return {slot for slot, key in lock_keys(cache).items() if key in held}


def leases(cache=None, held=None):
    """Every lease file, each with 'held': True while a process holds its slot lock.
    held: the held slot numbers (default: held_slots, read from /proc/locks now)."""
    cache = slot_dir() if cache is None else Path(cache)
    if not cache.is_dir():
        return []
    held = held_slots(cache) if held is None else held
    out = []
    for f in sorted(cache.glob("slot-*.lease")):
        d = _read(f)
        if d is None or not isinstance(d.get("slot"), int):
            continue
        out.append(dict(d, held=d["slot"] in held))
    return out


def live_panes(run=subprocess.run):
    """The tmux pane ids that exist now; an empty set when no tmux server runs; None when the
    read fails (unknown: nothing is released on it)."""
    try:
        r = run(["tmux", "list-panes", "-a", "-F", "#{pane_id}"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        err = (r.stderr or "").lower()
        if "no server running" in err or "error connecting" in err:
            return set()
        return None
    return {line.strip() for line in r.stdout.splitlines() if line.strip()}


def pid_alive(pid, proc=Path("/proc")):
    try:
        stat = (proc / str(int(pid)) / "stat").read_text()
    except (OSError, TypeError, ValueError):
        return False
    return stat.rsplit(")", 1)[-1].split()[:1] != ["Z"]


def owner_gone(lease, panes, alive=pid_alive):
    """True when the worker that took the lease is gone: its tmux pane (or, with no pane, the
    test-slot process) no longer exists. None when the panes are unknown."""
    pane = lease.get("pane")
    if pane:
        return None if panes is None else pane not in panes
    return not alive(lease.get("pid"))


def age(lease, now):
    return now - float(lease.get("started") or now)


def overdue(lease, now):
    return age(lease, now) > float(lease.get("max") or DEFAULT_MAX)


def stale(rows, now, panes, alive=pid_alive):
    """The held leases the sweep releases: older than their max, with the owner gone."""
    return [l for l in rows if l["held"] and overdue(l, now) and owner_gone(l, panes, alive) is True]


def describe(lease, now):
    where = f"tmux pane {lease['pane']}" if lease.get("pane") else f"pid {lease.get('pid')}"
    cmd = lease.get("cmd") or "?"
    return (f"test slot {lease['slot']} ({lease.get('unit')}, {cmd[:120]}) held for "
            f"{int(age(lease, now) // 60)} min by {where} in {lease.get('cwd') or '?'}")


def is_wrapper(pid, proc=Path("/proc")):
    """True if pid still runs test-slot (a recorded pid can be reused by another process)."""
    try:
        cmd = (proc / str(int(pid)) / "cmdline").read_bytes()
    except (OSError, TypeError, ValueError):
        return False
    return b"test-slot" in cmd or b"tangentswarm.testslot" in cmd


def sweep(now=None, cache=None, panes=None, held=held_slots, kill=kill_job, alive=pid_alive,
          wrapper=is_wrapper, signal_fn=os.kill, dry=False, settle=5.0, sleep=time.sleep):
    """The watchdog check (#405): release each lease older than its max whose owner pane is
    gone, and remove each lease file whose slot no process holds. Returns (released, failed):
    the leases released, and the leases whose slot is still held after the kill (their file
    stays, so the next pass tries again). dry: only the leases it would release.
    The leases are read and the jobs killed under leases.lock; the wait for the slot to go free
    is outside it, because a live wrapper drops its lease (under that lock) before it unlocks
    its slot (Codex on PR #417)."""
    now = time.time() if now is None else now
    cache = slot_dir() if cache is None else Path(cache)
    if not cache.is_dir():
        return [], []
    with leases_locked(cache):
        rows = leases(cache, held(cache))  # read again under the lock, right before acting
        if panes is None and any(l["held"] for l in rows):
            panes = live_panes()  # None (unknown): no lease with a pane is released
        if dry:
            return stale(rows, now, panes, alive), []
        for lease in rows:
            if not lease["held"]:
                lease_path(cache, lease["slot"]).unlink(missing_ok=True)
        targets = stale(rows, now, panes, alive)
        for lease in targets:
            kill(lease["unit"], bool(lease.get("scope")))
            pid = lease.get("pid")
            if pid and alive(pid) and wrapper(pid):
                try:
                    signal_fn(int(pid), signal.SIGTERM)
                except OSError:
                    pass

    def ours(lease):
        """True while the slot is still held and its lease is still this one (a newer job that
        took the slot after the release is not this lease)."""
        if lease["slot"] not in held(cache):
            return False
        d = _read(lease_path(cache, lease["slot"]))
        return d is None or d.get("unit") == lease["unit"]

    released, failed = [], []
    for lease in targets:
        waited = 0.0
        still = ours(lease)
        while still and waited < settle:
            sleep(0.2)
            waited += 0.2
            still = ours(lease)
        if still:
            failed.append(lease)
            with leases_locked(cache):
                path = lease_path(cache, lease["slot"])
                if _read(path) is None:
                    # the wrapper dropped it, but the slot is still held: keep it for the next pass
                    _write(path, {k: v for k, v in lease.items() if k != "held"})
            continue
        drop_lease(cache, lease["slot"], lease["unit"])
        released.append(lease)
    return released, failed


def findings(now=None, cache=None, panes=None, held=None, alive=pid_alive):
    """The sanity rows (#405): (lease, why) for each held lease older than its max, or whose
    owner pane is gone. Raises RuntimeError when the owner panes cannot be read."""
    now = time.time() if now is None else now
    rows = [l for l in leases(cache, held) if l["held"]]
    if rows and panes is None:
        panes = live_panes()
        if panes is None:
            raise RuntimeError("tmux list-panes failed: the owner panes are unknown")
    out = []
    for lease in rows:
        why = []
        if overdue(lease, now):
            why.append(f"longer than its max of {int(float(lease.get('max') or DEFAULT_MAX) // 60)} min")
        if owner_gone(lease, panes, alive):
            why.append("and its owner pane is gone" if why else "but its owner pane is gone")
        if why:
            out.append((lease, why))
    return out


def report(event, token, env=None, now=None):
    """Append one wait/acquire event to $TEST_SLOT_STATE_FILE (tangentswarm #737). One short
    O_APPEND write per line, so a reader sees whole lines or a partial last line it skips."""
    env = os.environ if env is None else env
    path = env.get(STATE_FILE_ENV)
    if not path:
        return
    line = json.dumps({"ev": event, "id": token, "pid": os.getpid(),
                       "t": time.time() if now is None else now}) + "\n"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)
    except OSError:
        pass


# -- priority (#738) --------------------------------------------------------------------------

def priority_path(cache, hold):
    return Path(cache) / f"priority-{hold}.want"


@contextlib.contextmanager
def priority_hold(cache=None, hold=None, cmd=""):
    """Keep a Staging priority hold while the block runs; yields its id. The file is locked
    before it gets its name (temp file plus rename), so a reader never sees a live hold as
    unlocked. On exit the file is removed before its lock goes."""
    cache = slot_dir() if cache is None else Path(cache)
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    hold = hold or uuid.uuid4().hex
    path = priority_path(cache, hold)
    tmp = cache / f".priority-{hold}.tmp"
    f = open(tmp, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(dict(hold=hold, pid=os.getpid(), started=time.time(), cmd=cmd[:300])))
        f.flush()
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        f.close()
        raise
    try:
        yield hold
    finally:
        path.unlink(missing_ok=True)
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


def _live(path):
    """True while the holder of a priority file keeps its lock. An unlocked file (its holder
    crashed) is removed. A missing file is not live."""
    try:
        f = open(path)
    except OSError:
        return False
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return False
        path.unlink(missing_ok=True)
        return False


def hold_live(cache, hold):
    return bool(hold) and _live(priority_path(cache, hold))


def live_holds(cache):
    """The ids of the live priority holds; removes the files of dead holders."""
    cache = Path(cache)
    for f in cache.glob(".priority-*.tmp"):
        # A holder that died between open and rename. A young temp file can be a live holder
        # between its open and its flock, so only an old one is touched.
        try:
            old = time.time() - f.stat().st_mtime > STALE_TMP
        except OSError:
            continue
        if old:
            _live(f)
    return sorted(f.name[len("priority-"):-len(".want")] for f in cache.glob("priority-*.want") if _live(f))


def waiting_holds(cache, rows=None):
    """The live priority holds that no held slot covers: the Staging callers that want a slot
    now. rows: the leases (default: read now)."""
    holds = live_holds(cache)
    if not holds:
        return []
    rows = leases(cache) if rows is None else rows
    covered = {l.get("hold") for l in rows if l.get("held") and l.get("hold")}
    return [h for h in holds if h not in covered]


def acquire(cache, slots, reserve=0):
    """Take one free slot lock and leave at least `reserve` other slots free for the priority
    waiters. Returns (slot, file) or None. The extra locks taken to count free slots are
    released before it returns."""
    if reserve >= slots:
        return None  # every slot is spoken for: do not even race the priority waiters for it
    got = []
    for slot in range(slots):
        lock = open(Path(cache) / f"slot-{slot}.lock", "a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            continue
        got.append((slot, lock))
        if len(got) > reserve:
            break
    keep = got[0] if len(got) > reserve else None
    for item in got:
        if item is not keep:
            fcntl.flock(item[1], fcntl.LOCK_UN)
            item[1].close()
    return keep


def report_wait(cache, waited, yielded, out=None):
    """Log who holds the slots and which priority holds this caller yields to (#738)."""
    now = time.time()
    rows = [l for l in leases(cache) if l["held"]]
    lines = [f"test-slot: waited {int(waited)} s for a slot"]
    lines += [f"  {describe(l, now)} (pid {l.get('pid')}, since {time.strftime('%H:%M:%S', time.localtime(float(l.get('started') or now)))})"
              for l in rows]
    if not rows:
        lines.append("  no lease file names the holder")
    for hold in yielded:
        d = _read(priority_path(cache, hold)) or {}
        lines.append(f"  yielding to Staging priority hold {hold} (pid {d.get('pid')}, {(d.get('cmd') or '?')[:120]})")
    print("\n".join(lines), file=sys.stderr if out is None else out, flush=True)


# -- the wrapper ------------------------------------------------------------------------------

def run_capped(command, env, lock_fd, memmax_text, memmax, unit, use_scope, max_s, kill=kill_job):
    """Run command under the memory cap and the max runtime, then kill what is left of its job.
    Returns (exit_status, killed_by_cap, expired)."""
    env = dict(env)
    env.setdefault("VITEST_MAX_WORKERS", "1")
    env.setdefault("VITEST_MAX_THREADS", "1")
    env[TAG] = unit
    inner = ["nice", "-n", "10"]
    if shutil.which("ionice"):
        inner += ["ionice", "-c3"]
    inner += command
    if use_scope:
        argv = ["systemd-run", "--user", "--quiet", f"--slice={SLICE}", "--scope", f"--unit={unit}",
                "-p", f"MemoryMax={memmax_text}", "-p", "MemorySwapMax=0", "-p", "CPUWeight=20",
                "-p", "IOWeight=20", "-p", "OOMPolicy=kill", "-p", "TimeoutStopSec=10", "--", *inner]
    else:
        print(f"test-slot: warning: no usable systemd user scope; enforcing {memmax_text} cap with an RSS watchdog",
              file=sys.stderr, flush=True)
        argv = inner
    proc = subprocess.Popen(argv, env=env, pass_fds=(lock_fd,))
    state = {"oom": False, "stop": False}

    def forward(signum, _frame):
        try:
            proc.send_signal(signum)
        except ProcessLookupError:
            pass

    old = {sig: signal.signal(sig, forward) for sig in (signal.SIGTERM, signal.SIGHUP)}

    def watch():
        cg, base = None, 0
        while not state["stop"]:
            if use_scope:
                cg = cg or cgroup_dir(proc.pid, unit)
                if cg is not None and oom_count(cg) > base:
                    state["oom"] = True
            else:
                total, pids = tree_rss(proc.pid)
                if total > memmax:
                    state["oom"] = True
                    for pid in pids:
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except OSError:
                            pass
            time.sleep(0.25)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    expired = False
    try:
        try:
            rc = proc.wait(timeout=max_s)
        except subprocess.TimeoutExpired:
            expired = True
            kill(unit, use_scope, env)
            try:
                rc = proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = proc.wait()
    finally:
        state["stop"] = True
        thread.join(timeout=2)
        for sig, handler in old.items():
            signal.signal(sig, handler)
        # #405: the main command is done; nothing of its job may keep the slot
        kill(unit, use_scope, env)
    status = rc if rc >= 0 else 128 - rc
    if use_scope and not state["oom"] and not expired and status == 137:
        # Poll may have missed a fast kill; the user journal records OOM kills of the unit.
        try:
            out = subprocess.run(["journalctl", "--user", "-q", "--no-pager", "-u", f"{unit}.scope", "-n", "20"],
                                 capture_output=True, text=True, timeout=10).stdout
            state["oom"] = "oom" in out.lower()
        except (OSError, subprocess.TimeoutExpired):
            pass
    return status, state["oom"], expired


def main(argv=None, run=run_capped):
    argv = sys.argv[1:] if argv is None else list(argv)
    if not argv:
        print("usage: test-slot <command...>", file=sys.stderr)
        return 2
    try:
        slots = int(os.environ.get("TEST_SLOTS", "1"))
        if slots < 1:
            raise ValueError()
    except ValueError:
        print("test-slot: TEST_SLOTS must be a positive integer", file=sys.stderr)
        return 2
    memmax_text = os.environ.get("TEST_SLOT_MEMMAX", "2G")
    try:
        memmax = parse_size(memmax_text)
    except (ValueError, IndexError):
        print("test-slot: TEST_SLOT_MEMMAX must be a size like 2G or 1536M (at least 64M)", file=sys.stderr)
        return 2
    try:
        max_s = max_seconds()
    except ValueError:
        print("test-slot: TEST_SLOT_MAX_SECONDS must be a positive integer", file=sys.stderr)
        return 2
    try:
        wait_log = wait_log_seconds()
    except ValueError:
        print("test-slot: TEST_SLOT_WAIT_LOG must be a number of seconds", file=sys.stderr)
        return 2
    high = os.environ.get(PRIORITY_ENV, "").lower() == "high"
    parent_hold = (os.environ.get(HOLD_ENV) or None) if high else None
    cache = slot_dir()
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    notice = False
    token = uuid.uuid4().hex
    report("wait", token)
    own = contextlib.ExitStack()  # this waiter's own priority hold, while it waits
    own_hold = None
    t0 = time.monotonic()
    next_log = wait_log
    with own:
        while True:
            yielded = [] if high else waiting_holds(cache)
            got = acquire(cache, slots, reserve=len(yielded))
            if got is not None and not high:
                # Read the holds again now that the lock is ours (Codex on PR #740): a Staging
                # group can drop its lease and unlock between the read above and acquire, which
                # uncovers its hold. A Staging job drops its lease before it unlocks, so this read
                # sees every hold that the lock we took was freed for.
                now = waiting_holds(cache)
                if len(now) > len(yielded):
                    fcntl.flock(got[1], fcntl.LOCK_UN)
                    got[1].close()
                    got, yielded = None, now
            if got is not None:
                break
            if high and own_hold is None and not hold_live(cache, parent_hold):
                own_hold = own.enter_context(priority_hold(cache, cmd=" ".join(argv)))
            if not notice:
                print(f"test-slot: waiting for one of {slots} test/browser slots"
                      + (" (Staging priority)" if high else ""), file=sys.stderr, flush=True)
                notice = True
            waited = time.monotonic() - t0
            if waited >= next_log:
                report_wait(cache, waited, yielded)
                next_log = waited + WAIT_LOG_REPEAT
            time.sleep(PRIORITY_POLL if high else POLL)
        slot, lock = got
        report("acquired", token)
        waited = time.monotonic() - t0
        if notice and waited >= wait_log:
            print(f"test-slot: got slot {slot} after {int(waited)} s", file=sys.stderr, flush=True)
        # Inherit the lease: if the wrapper dies, its command still holds it.
        unit = f"swarm-test-{uuid.uuid4().hex}"
        try:
            command = vitest_limits(argv)
            env = dict(os.environ)
            env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
            if not shutil.which(command[0], path=env.get("PATH")):
                if "/" in command[0] and os.path.exists(command[0]):
                    raise PermissionError()
                raise FileNotFoundError()
            use_scope = (not env.get("TEST_SLOT_NO_SCOPE") and user_bus_ok(env)
                         and scope_works(env, memmax_text))
            write_lease(cache, dict(slot=slot, pid=os.getpid(), unit=unit, scope=use_scope,
                                    pane=os.environ.get("TMUX_PANE") or None, cwd=os.getcwd(),
                                    started=time.time(), max=max_s, cmd=" ".join(argv)[:300],
                                    priority=high, hold=parent_hold, waited=round(waited, 1)))
            own.close()  # the slot is ours: the own hold is done (a parent hold is now covered)
            status, killed, expired = run(command, env, lock.fileno(), memmax_text, memmax, unit,
                                          use_scope, max_s)
            if expired:
                print(f"test-slot: the job ran past the max of {max_s} s (TEST_SLOT_MAX_SECONDS); "
                      "killed it and every process it started, and released the slot", file=sys.stderr, flush=True)
                return EXPIRED
            if killed:
                print(f"test-slot: killed by memory cap {memmax_text}; run fewer files or --maxWorkers=1",
                      file=sys.stderr, flush=True)
                return status if status != 0 else 137
            return status
        except FileNotFoundError:
            print(f"test-slot: command not found: {argv[0]}", file=sys.stderr)
            return 127
        except PermissionError:
            print(f"test-slot: command not executable: {argv[0]}", file=sys.stderr)
            return 126
        finally:
            drop_lease(cache, slot, unit)
            # Release the shared open-file-description lock even if a detached
            # server inherited this fd. Closing only our copy leaves it leased forever.
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()


def entry():
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    entry()
