"""swarm-staging-tests: run a repo's Merging tests on this host or on GitHub, per repo (PR #677).

The Merging step (the Merging place) and the Ready merge of a staged repo need its Linux tests
to pass on the PR head. A local run tests the head merged onto the current origin/main
(merge_main, tangentswarm #795). "github" (the default) dispatches the GitHub workflows, as
before. "local" runs the repo's scripts/affected-tests here instead, in ~/bin/test-slot, in a
detached worktree of its own. No GitHub workflow file changes: switch back to "github" at any time.

tangentswarm #803: the groups run in the Merging slice of test-slot (normal priority, a 3G cap,
2 vitest workers; [staging_tests] memmax, vitest_workers), and up to 2 groups run at once
([staging_tests] parallel_groups; 1 runs them one after the other, as before). A second group
starts only when MemAvailable is at least [staging_tests] parallel_mem_floor (default 3G), and
mna and mna-diagram never run at the same time (EXCLUSIVE). Each group carries its own run tag
(<run tag>-<group>), so the end of one group never kills a sibling group.

The mode of a repo comes from the first of these that names it:
  1. the override file ~/.local/state/swarm-flow/staging-tests.json (swarm-staging-tests
     REPO local|github sets it; swarm-staging-tests REPO config clears it). It takes effect on
     the next cascade pass, with no restart.
  2. [staging_tests] mode in config.toml (config.example.toml has the keys).
  3. the prototype file ~/.local/state/swarm-flow/test-mode, for tangentcode/platform only.
  4. "github".
"local" needs <checkout>/scripts/affected-tests. Without it the repo stays on "github".

    swarm-staging-tests                         the mode of each configured repo, and why
    swarm-staging-tests REPO local|github       set the override for REPO
    swarm-staging-tests REPO config             clear the override: config.toml decides
    swarm-staging-tests --head SHA REPO status  the local run record of one head
"""
from __future__ import annotations

import argparse
import contextlib
import copy
from contextlib import contextmanager
import fcntl
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import json
import os
import re
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import codecs
import threading
import queue
import time
import uuid

from . import config
from . import fetchretry
from . import localcfg
from . import proc as procs
from . import suiteprogress
from . import testpg
from . import testslot

MODES = ('local', 'github')
DEFAULT_MODE = 'github'
STATE_ROOT = Path.home() / '.local/state/swarm-flow'
OVERRIDES = STATE_ROOT / 'staging-tests.json'
LEGACY_MODE_FILE = STATE_ROOT / 'test-mode'  # the prototype's switch (platform only)
LEGACY_MODE_REPO = localcfg.MAIN_REPO
STATE_DIR = STATE_ROOT / 'local-tests'  # <STATE_DIR>/<owner>__<repo>/<head>.json
WORKTREE_ROOT = STATE_ROOT / 'local-ci'  # <WORKTREE_ROOT>/<owner>__<repo>
DEPS_DIR = STATE_ROOT / 'local-test-deps'  # keyed by the lockfile digest, shared by repos
TEST_SLOT = Path.home() / 'bin/test-slot'
RUNNER_SCRIPT = 'scripts/affected-tests'
NESTED_PACKAGES = ('svc/mcp', 'api/ts')
# tangentswarm #838: packages with no tracked package-lock.json. Their node_modules come from npm
# install, as in auth.yml, and only when a group that runs in them is selected (_use_unlocked).
UNLOCKED_PACKAGES = ('auth',)
DEFAULT_TIMEOUT_MINUTES = 30
# tangentswarm #737: timeout_minutes counts only test execution. The time a run waits for
# runner.lock or a test slot counts toward this separate, generous cap instead.
DEFAULT_WAIT_TIMEOUT_MINUTES = 180
SLOT_STATE_ENV = 'TEST_SLOT_STATE_FILE'  # tangentswarm.testslot.STATE_FILE_ENV
# A run that ends in a runner setup error (status 'error') is started again after this.
DEFAULT_SETUP_RETRY_MINUTES = 30
# tangentswarm #772: a run whose runner died, was interrupted or did not start (runner_gone) is
# started again after this, not after setup_retry_minutes: the single Merging slot must not idle
# for 30 min after a restart of swarm-promoted. Only DEFAULT_RUNNER_RETRY_MAX such quick retries
# in a row; after that a death waits setup_retry_minutes, as a setup error.
DEFAULT_RUNNER_RETRY_MINUTES = 2
DEFAULT_RUNNER_RETRY_MAX = 3
RUNNER_UNIT_PREFIX = 'swarm-localtests-'
HEAD_RE = re.compile(r'^[0-9a-f]{7,64}$')
# tangentswarm #803: the Merging speedups. Each is a [staging_tests] key in config.toml.
DEFAULT_VITEST_WORKERS = 2  # vitest_workers: --maxWorkers of a Merging vitest run
DEFAULT_MEMMAX = '3G'  # memmax: the memory cap of one Merging test-slot job
DEFAULT_PARALLEL_GROUPS = 2  # parallel_groups: the groups of one run at once (1: one by one)
DEFAULT_PARALLEL_MEM_FLOOR = '3G'  # parallel_mem_floor: MemAvailable to start a second group
# Groups that must never run at the same time: mna and mna-diagram share CARGO_TARGET_DIR and
# the mna test homes under it.
EXCLUSIVE = (frozenset({'mna', 'mna-diagram'}),)
# tangentswarm #918: the groups that only a full CI run of main runs, never the run of a PR
# (full_only): the drives of the real app, 10 to 17 minutes each.
DEFAULT_FULL_ONLY = ('mna-app', 'mna-diagram')


def vitest_workers() -> int:
    """tangentswarm #803: the vitest workers of a Merging run ([staging_tests] vitest_workers)."""
    v = config.get('staging_tests', 'vitest_workers', default=DEFAULT_VITEST_WORKERS)
    try:
        return max(1, int(v))
    except (TypeError, ValueError):  # a bad config value must not fail every run
        return DEFAULT_VITEST_WORKERS


def memmax() -> str:
    """tangentswarm #803: the memory cap of one Merging test-slot job ([staging_tests] memmax)."""
    v = str(config.get('staging_tests', 'memmax', default=DEFAULT_MEMMAX))
    try:
        testslot.parse_size(v)
    except (ValueError, IndexError):  # a bad value: the default, not a refusal in each test-slot call
        return DEFAULT_MEMMAX
    return v


def parallel_groups() -> int:
    """tangentswarm #803: how many groups of one run may run at once ([staging_tests]
    parallel_groups); 1 runs them one after the other."""
    v = config.get('staging_tests', 'parallel_groups', default=DEFAULT_PARALLEL_GROUPS)
    try:
        return max(1, int(v))
    except (TypeError, ValueError):
        return 1  # in doubt: one group at a time


def parallel_mem_floor() -> int:
    """tangentswarm #803: the MemAvailable (bytes) that a second group needs to start
    ([staging_tests] parallel_mem_floor, a size such as 3G)."""
    v = str(config.get('staging_tests', 'parallel_mem_floor', default=DEFAULT_PARALLEL_MEM_FLOOR))
    try:
        return testslot.parse_size(v)
    except (ValueError, IndexError):
        return testslot.parse_size(DEFAULT_PARALLEL_MEM_FLOOR)


def mem_available(meminfo: Path = Path('/proc/meminfo')) -> int:
    """MemAvailable in bytes; 0 when it cannot be read (then the groups run one by one)."""
    try:
        for line in meminfo.read_text().splitlines():
            if line.startswith('MemAvailable:'):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def exclusive(name: str, running) -> bool:
    """True when group name must not start while the groups in running run (EXCLUSIVE)."""
    return any(name in pair and any(r in pair for r in running) for pair in EXCLUSIVE)


def staging_argv(argv, workers: int) -> list:
    """tangentswarm #803: argv of a Merging group with its vitest limits rewritten for workers:
    each --maxWorkers flag (--maxWorkers=N or --maxWorkers N) gets workers, and with more than
    one worker the --no-file-parallelism flags go. scripts/affected-tests puts --maxWorkers=1
    --no-file-parallelism on its vitest commands; an argv without those flags stays as it is."""
    argv = list(argv)
    if workers <= 1:
        return argv
    out, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a == '--maxWorkers':
            out.append(f'--maxWorkers={workers}')
            i += 2
            continue
        if a.startswith('--maxWorkers='):
            out.append(f'--maxWorkers={workers}')
        elif a not in testslot.NO_FILE_PARALLELISM:
            out.append(a)
        i += 1
    return out


def retry_argv(files, workers: int) -> list:
    """The serial-retry command of flaky vitest files, with the Merging vitest workers (#803)."""
    return staging_argv(['npx', 'vitest', 'run', '--maxWorkers=1', '--no-file-parallelism', *files],
                        workers)


def slot_env(base: dict | None = None, hold: str | None = None) -> dict:
    """The environment of a test-slot run of the Merging runner: Merging priority (#738), so
    test-slot gives it the next free slot ahead of worker jobs; hold: the id of the priority
    hold that run_once keeps across its groups. tangentswarm #803: the Merging memory cap and
    vitest workers too; test-slot runs it in the Merging slice at normal priority."""
    env = dict(os.environ if base is None else base)
    env[testslot.PRIORITY_ENV] = 'high'
    env['TEST_SLOT_MEMMAX'] = memmax()
    env['VITEST_MAX_WORKERS'] = env['VITEST_MAX_THREADS'] = str(vitest_workers())
    if hold:
        env[testslot.HOLD_ENV] = hold
    return env


class SetupError(Exception):
    """The runner could not set up the tests (its venv, a missing test package). It is not
    the PR's fault: the run record gets status 'error', and nobody sends the PR back."""


class HostError(SetupError):
    """tangentswarm #755: the test runner failed on this host, not a test of the PR (a vitest
    run in which every test passed and the only error is the worker RPC timeout). The run
    record gets status 'error', as a SetupError: it is run again after setup_retry_s()."""


# ---------------------------------------------------------------- settings

def _per_repo(key, repo, default=None):
    """[staging_tests] KEY: a table keyed by owner/repo, or one value for every repo."""
    v = config.get('staging_tests', key, default=None)
    if isinstance(v, dict):
        return v.get(repo, default)
    return default if v is None else v


def checkout(repo: str) -> Path:
    """The plain clone the local runner fetches into (default ~/ver/<repo name>)."""
    v = _per_repo('checkout', repo)
    return Path(os.path.expanduser(str(v))) if v else localcfg.worktrees() / repo.split('/')[-1]


def worktree(repo: str) -> Path:
    return WORKTREE_ROOT / slug(repo)


def suites(repo: str):
    """The groups to run (a tuple), or None for every group scripts/affected-tests picks."""
    v = _per_repo('suites', repo)
    return tuple(v) if v is not None else None


def full_only(repo: str) -> tuple:
    """tangentswarm #918: the groups that the run of a PR never runs, also when suites() names them
    ([staging_tests] full_only). The nightly run of main (scheduledci) runs them."""
    v = _per_repo('full_only', repo, DEFAULT_FULL_ONLY)
    return (v,) if isinstance(v, str) else tuple(v)


def py_requirements(repo: str) -> tuple:
    """The pip install arguments of the runner venv ("-r PATH" for a requirements file of the
    repo), or () when the repo has none: then the runner uses <checkout>/.venv when it exists."""
    v = _per_repo('python_requirements', repo)
    if isinstance(v, str):
        v = [v]
    return tuple(str(x) for x in v or ())


def postgres_groups(repo: str) -> dict:
    """tangentswarm #838: the groups that run a second time on Postgres ([staging_tests]
    postgres_groups): {group: (the name of the Postgres group, the variable that gets the
    server's URL)}. The server is a throwaway one (testpg.py), never the host's own."""
    out = {}
    for name, v in localcfg.table('staging_tests', 'postgres_groups').get(repo, {}).items():
        if not isinstance(v, (list, tuple)) or len(v) != 2 or not all(isinstance(x, str) and x for x in v):
            raise SetupError(f'[staging_tests] postgres_groups {name} must be [group name, variable] (got {v!r})')
        out[name] = (v[0], v[1])
    return out


def postgres_bin() -> Path:
    """tangentswarm #838: the directory of initdb and postgres ([staging_tests] postgres_bin)."""
    v = config.get('staging_tests', 'postgres_bin', default=testpg.DEFAULT_BIN)
    return Path(os.path.expanduser(str(v)))


def setup_retry_s() -> int:
    v = config.get('staging_tests', 'setup_retry_minutes', default=DEFAULT_SETUP_RETRY_MINUTES)
    return int(float(v) * 60)


def runner_retry_s() -> int:
    """tangentswarm #772: the wait before a dead runner is started again. Never longer than
    setup_retry_s()."""
    v = config.get('staging_tests', 'runner_retry_minutes', default=DEFAULT_RUNNER_RETRY_MINUTES)
    return min(max(0, int(float(v) * 60)), setup_retry_s())


def runner_retry_max() -> int:
    """tangentswarm #772: the quick retries of a dead runner in a row, for one head."""
    v = config.get('staging_tests', 'runner_retry_max', default=DEFAULT_RUNNER_RETRY_MAX)
    return max(0, int(v))


def retry_after_s(st: dict | None) -> int:
    """The wait after 'error' record st finished before start() runs its head again: the
    quick runner_retry_s() when its runner died (runner_gone) and fewer than runner_retry_max()
    quick retries came before it, else setup_retry_s(). A record written before #772 has no
    gone_retries: it counts as 0."""
    if runner_gone(st) and _gone_retries(st) < runner_retry_max():
        return runner_retry_s()
    return setup_retry_s()


def _gone_retries(st: dict | None) -> int:
    try:
        return max(0, int((st or {}).get('gone_retries') or 0))
    except (TypeError, ValueError):
        return 0


def timeout_s() -> int:
    v = config.get('staging_tests', 'timeout_minutes', default=DEFAULT_TIMEOUT_MINUTES)
    return int(float(v) * 60)


def limit_s(st: dict | None) -> int:
    """The limit on the test execution of run record st: its own limit_s (a scheduled run,
    tangentswarm #839, takes longer than a Merging run), else timeout_s()."""
    v = (st or {}).get('limit_s')
    return int(v) if isinstance(v, (int, float)) and v > 0 else timeout_s()


def wait_timeout_s() -> int:
    v = config.get('staging_tests', 'wait_timeout_minutes', default=DEFAULT_WAIT_TIMEOUT_MINUTES)
    return int(float(v) * 60)


def slug(repo: str) -> str:
    owner, _, name = repo.partition('/')
    if not owner or not name or '/' in name or owner in ('.', '..') or name in ('.', '..'):
        raise ValueError(f"repo {repo!r}: want owner/name")
    return f'{owner}__{name}'


# ---------------------------------------------------------------- the switch

@contextmanager
def _flock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


@contextmanager
def _env(name: str, value: str):
    """Set os.environ[name] for the block, then put back what was there."""
    old = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = old


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(text)
    os.replace(tmp, path)


def load_overrides(path: Path | None = None) -> dict:
    """{owner/repo: {'mode': 'local'|'github', 'at': epoch}}; bad entries are dropped."""
    try:
        d = json.loads(Path(path or OVERRIDES).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict) and v.get('mode') in MODES}


def set_override(repo: str, mode_: str | None, path: Path | None = None,
                 now: float | None = None) -> dict:
    """Set REPO's override (mode_ 'local' or 'github'), or clear it (mode_ None). The read,
    the change and the write hold one lock, and the write is atomic: two callers that switch
    two repos at the same time keep both changes."""
    slug(repo)
    if mode_ is not None and mode_ not in MODES:
        raise ValueError(f"mode {mode_!r}: want one of {', '.join(MODES)}")
    p = Path(path or OVERRIDES)
    with _flock(p.with_name(p.name + '.lock')):
        d = load_overrides(p)
        if mode_ is None:
            d.pop(repo, None)
        else:
            d[repo] = {'mode': mode_, 'at': int(time.time() if now is None else now)}
        _atomic_write(p, json.dumps(d, indent=1, sort_keys=True) + '\n')
    return d


def _wanted(repo: str, overrides: Path | None = None) -> tuple[str, str]:
    o = load_overrides(overrides).get(repo)
    if o:
        return o['mode'], 'override (swarm-staging-tests)'
    c = _per_repo('mode', repo)
    if isinstance(c, str) and c.strip().lower() in MODES:
        return c.strip().lower(), 'config.toml [staging_tests] mode'
    if repo == LEGACY_MODE_REPO:
        try:
            v = LEGACY_MODE_FILE.read_text().strip().lower()
            if v in MODES:
                return v, f'legacy file {LEGACY_MODE_FILE}'
        except OSError:
            pass
    return DEFAULT_MODE, 'default'


def mode_why(repo: str, overrides: Path | None = None) -> tuple[str, str]:
    """(mode, why). "local" falls back to "github" when the runner script is missing."""
    want, why = _wanted(repo, overrides)
    if want == 'local':
        script = checkout(repo) / RUNNER_SCRIPT
        if not script.exists():
            return 'github', f'{why} says local, but {script} is missing'
    return want, why


def mode(repo: str) -> str:
    return mode_why(repo)[0]


def is_local(repo: str) -> bool:
    return mode(repo) == 'local'


# ---------------------------------------------------------------- run records

def repo_dir(repo: str, state_dir: Path | None = None) -> Path:
    return (state_dir or STATE_DIR) / slug(repo)


def state_path(repo: str, head: str, state_dir: Path | None = None) -> Path:
    if not HEAD_RE.match(head or ''):
        raise ValueError(f"head {head!r}: want a hex commit sha")
    return repo_dir(repo, state_dir) / f'{head}.json'


@contextmanager
def _state_lock(repo: str, state_dir: Path | None = None):
    with _flock(repo_dir(repo, state_dir) / '.state.lock'):
        yield


def read_state(repo: str, head: str, state_dir: Path | None = None) -> dict | None:
    """The run record of repo at head. A record of the prototype (flat <head>.json, no repo
    dir) is read too, when its repo matches."""
    for p in (state_path(repo, head, state_dir), (state_dir or STATE_DIR) / f'{head}.json'):
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and d.get('repo') == repo:
            return d
    return None


def write_state(repo: str, head: str, data: dict, state_dir: Path | None = None) -> None:
    """Write the run record (atomic). Callers that read, change and write hold _state_lock."""
    _atomic_write(state_path(repo, head, state_dir), json.dumps(data, indent=1, sort_keys=True))


def _save(repo: str, head: str, data: dict, state_dir: Path | None = None) -> None:
    with _state_lock(repo, state_dir):
        write_state(repo, head, data, state_dir)


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _read_events(path) -> list:
    """The events of one or more test-slot events files (#737); bad or partial lines skipped."""
    paths = [path] if isinstance(path, (str, Path)) else list(path or ())
    out = []
    for p in paths:
        if not p:
            continue
        try:
            text = Path(p).read_text(errors='replace')
        except OSError:
            continue
        for line in text.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get('id') and isinstance(e.get('t'), (int, float)):
                out.append(e)
    return out


def _union(spans) -> list:
    """The time ranges spans, merged where they overlap."""
    out = []
    for a, b in sorted(spans):
        if b <= a:
            continue
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _minus_length(spans, cut) -> float:
    """The length of the union of spans that lies outside the union of cut."""
    total = 0.0
    cut = _union(cut)
    for a, b in _union(spans):
        total += b - a
        for c, d in cut:
            total -= max(0.0, min(b, d) - max(a, c))
    return total


def exec_spans(st: dict, now: float) -> list:
    """tangentswarm #803 (Codex on PR #805): the time ranges in which a group of the run executes:
    each command of the group from its 'acquired' event (in the group's own events file) to its
    next wait or the group's end (group_ends), or to now while it runs. A wait of a sibling group
    in such a range is not idle time; a wait of the group itself never is in one."""
    ends = st.get('group_ends') or {}
    out = []
    for path in st.get('group_events') or []:
        end = ends.get(str(path))
        end = float(end) if isinstance(end, (int, float)) else now
        # One range per command (Codex on PR #805): a group runs its commands one after the
        # other (the group command, then a vitest retry), so a command executes from its
        # 'acquired' to the next 'wait' of the group, or to the group's end.
        evs = sorted({(float(e['t']), e['ev'], e['id']) for e in _read_events(path)
                      if e.get('ev') in ('wait', 'acquired')})
        for i, (t, ev, _id) in enumerate(evs):
            if ev != 'acquired':
                continue
            nxt = next((u for u, ev2, _ in evs[i + 1:] if ev2 == 'wait'), None)
            out.append((t, min(end, nxt) if nxt is not None else end))
    return out


def slot_wait_s(path, now: float, busy=()) -> float:
    """tangentswarm #737: the seconds the test-slot calls of a run waited for a slot, from the
    events file that test-slot appends to ($TEST_SLOT_STATE_FILE). A wait with no 'acquired'
    event counts up to now while its test-slot process lives; a dead one that never got the
    slot counts nothing. Events are keyed by id, so a duplicate line counts once, and a bad or
    partial line is skipped. tangentswarm #803: path can be a list of files (the run's and each
    group's), and waits that overlap in time (two groups that wait at once) count once. busy:
    the time ranges in which a group executes (exec_spans); a wait counts only outside them."""
    waits, got = {}, {}
    for e in _read_events(path):
        if e.get('ev') == 'wait':
            waits.setdefault(e['id'], (float(e['t']), e.get('pid')))
        elif e.get('ev') == 'acquired':
            got.setdefault(e['id'], float(e['t']))
    spans = []
    for key, (t0, pid) in waits.items():
        if key in got:
            spans.append((t0, max(t0, got[key])))
        elif isinstance(pid, int) and _pid_alive(pid):
            spans.append((t0, max(t0, now)))
    return _minus_length(spans, busy)


def clocks(st: dict, now: float) -> tuple[float, float]:
    """tangentswarm #737: (wait_s, exec_s) of a run record at now. wait_s is the time spent
    waiting for runner.lock and for test slots; exec_s is the rest since the runner got
    runner.lock. A record without exec_clock was written before #737: all of its time counts
    as execution, as before."""
    started = float(st.get('started') or now)
    if not st.get('exec_clock'):
        return 0.0, max(0.0, now - started)
    ex0 = st.get('exec_started_at')
    if not isinstance(ex0, (int, float)):  # still waiting for runner.lock
        return max(0.0, now - started), 0.0
    slot = slot_wait_s([st.get('slot_events'), *(st.get('group_events') or [])], now,
                       busy=exec_spans(st, now))
    lock = float(st.get('lock_wait_s') or 0.0)
    return lock + slot, max(0.0, now - float(ex0) - slot)


def _verdict(repo: str, head: str, state_dir: Path | None, now: float | None):
    """verdict() without the lock: the caller holds _state_lock."""
    st = read_state(repo, head, state_dir)
    if not st:
        return 'missing', None
    status = st.get('status')
    if status == 'fail' and runner_gone(st):  # tangentswarm #752: a record written before the fix
        return 'error', dict(st, status='error')
    if status in ('pass', 'fail', 'error'):
        return status, st
    if status != 'running':
        return 'missing', None
    t = time.time() if now is None else now
    pid = st.get('pid')
    limit = limit_s(st)
    if pid and not _pid_alive(pid):  # tangentswarm #752: the host's fault, not the PR's
        end_all(st)  # #763: what its groups started dies with it
        st.update(status='error', finished=int(t),
                  error=f'local test runner (pid {pid}) exited unexpectedly')
        suiteprogress.close(st.get('suites'), suiteprogress.ERROR, t)  # #799 (Codex P2 on PR #801)
        write_state(repo, head, st, state_dir)
        return 'error', st
    wait, exec_ = clocks(st, t)
    wait_limit = wait_timeout_s()
    if exec_ > limit or wait > wait_limit:
        if pid and _pid_alive(pid):
            try:
                procs.signal_group(os.getpgid(pid), signal.SIGTERM)
            except OSError:
                pass
        end_all(st)  # #763: also a driver that left the process group
        if exec_ > limit:
            error = f'{TIMEOUT_ERROR} after {limit // 60} min of test execution'
        else:  # a deadlocked slot or lock: not a test that ran too long
            error = f'{WAIT_TIMEOUT_ERROR} after {wait_limit // 60} min'
        st.update(status='fail', finished=int(t), timed_out=True, wait_timed_out=exec_ <= limit,
                  wait_s=round(wait, 1), exec_s=round(exec_, 1), error=error)
        suiteprogress.close(st.get('suites'), suiteprogress.ERROR, t)  # #799: the kill ended them
        write_state(repo, head, st, state_dir)
        return 'fail', st
    return 'running', st


# tangentswarm #752: the runner died, was interrupted or did not start. That says nothing about
# the PR: the record is a runner error ('error', as #712), held and run again after
# setup_retry_s(), never a test failure. A 'fail' record with such an error text was written
# before #752: runner_gone() marks it, and _verdict() reads it as 'error'.
RUNNER_GONE_RE = re.compile(r'^local test runner (\(pid \d+\) exited unexpectedly|was interrupted'
                            r'|did not start\b)')


def runner_gone(st: dict | None) -> bool:
    """True when record st ended because its runner process died, was interrupted or did not
    start (tangentswarm #752), not because a test failed or timed out."""
    if not st or st.get('timed_out'):
        return False
    return bool(RUNNER_GONE_RE.match(str(st.get('error') or '')))


TIMEOUT_ERROR = 'local tests timed out'
# tangentswarm #737: it starts with TIMEOUT_ERROR, so is_timeout() is True as for an execution timeout.
WAIT_TIMEOUT_ERROR = f'{TIMEOUT_ERROR} waiting for runner.lock or a test slot'


def is_timeout(st: dict | None) -> bool:
    """True when record st is a failed local run that hit timeout_s() or wait_timeout_s().
    It is a local failure like any other: no caller starts GitHub Actions for it (tangentswarm
    #837). An old record has no timed_out flag: its error text marks it."""
    if not st or st.get('status') != 'fail':
        return False
    return bool(st.get('timed_out')) or str(st.get('error') or '').startswith(TIMEOUT_ERROR)


def stale_fail(st: dict | None, before: float | None) -> bool:
    """tangentswarm #755: True when record st is a failed run (a timeout too, #837) that
    finished before time before, so a new Merging entry at that time runs the tests again on
    the same head instead of reusing the old failure."""
    if not st or st.get('status') != 'fail' or before is None:
        return False
    fin = st.get('finished')
    return isinstance(fin, (int, float)) and fin < before


def verdict(repo: str, head: str, state_dir: Path | None = None,
            now: float | None = None) -> tuple[str, dict | None]:
    """('pass' | 'fail' | 'error' | 'running' | 'missing', record). 'error' is a runner setup
    error (tangentswarm #712) or a runner that died, was interrupted or did not start (#752):
    not the PR's fault, so no caller sends the PR back for it. A running record whose runner
    died becomes 'error'; one that ran too long becomes 'fail'. The check and that write
    hold the state lock, so a runner that finishes at the same moment is not overwritten with
    a stale 'fail'."""
    with _state_lock(repo, state_dir):
        return _verdict(repo, head, state_dir, now)


CANCELED = 'canceled'  # tangentswarm #781: a run stopped by Cancel in the Merge Queue modal


def cancel(repo: str, head: str, why: str = '', state_dir: Path | None = None,
           now: float | None = None, kill=None) -> dict | None:
    """tangentswarm #781: stop the running local test run of (repo, head): Cancel in the Merge
    Queue modal took its PR out of the Merging place. The kill and the write hold the state
    lock, so a runner that finishes at the same moment is not mixed with the cancel. The record
    gets status CANCELED, which verdict() reads as 'missing': the next entry of the PR starts a
    new run, and no caller reads the stop as a test failure. The runner does not write over it
    (run_once: save). Returns the canceled record, or None when no run was running."""
    t = time.time() if now is None else now
    with _state_lock(repo, state_dir):
        st = read_state(repo, head, state_dir)
        if not st or st.get('status') != 'running':
            return None
        pid = st.get('pid')
        if pid and _pid_alive(pid):
            try:
                (kill or procs.signal_group)(os.getpgid(pid), signal.SIGTERM)
            except OSError:
                pass
        end_all(st)
        st.update(status=CANCELED, finished=int(t), current_group=None,
                  error=f"local test run canceled{': ' + why if why else ''}")
        suiteprogress.close(st.get('suites'), suiteprogress.CANCELED, t)  # #799
        write_state(repo, head, st, state_dir)
        return st


def summary(st: dict | None) -> str:
    if not st:
        return 'unknown'
    names = [g['name'] for g in st.get('groups') or []]
    dur = st.get('duration_s')
    dur_s = f' ({dur:.1f}s)' if isinstance(dur, (int, float)) else ''
    return (', '.join(names) if names else 'no local suites affected') + dur_s


def fail_log(st: dict | None, max_chars: int = 4000) -> str:
    if not st or not st.get('log'):
        return ''
    try:
        return Path(st['log']).read_text(errors='replace')[-max_chars:]
    except OSError:
        return ''


LINUX_PART = re.compile(r'Linux GitHub (.*?)(; other GitHub failures: .*)?$')


def gate_rows(rows: list, repo: str, head: str, state_dir: Path | None = None) -> list:
    """When local tests passed on head, satisfy the Linux-test part of hr-gate row 5
    ('5 CI green (Linux)'). Codex on PR #677: only that part. A row that also names other
    GitHub failures ('Linux GitHub ...; other GitHub failures: [build=failure]') stays failed
    with those failures, and a row text that names no Linux test state stays as it is."""
    from .advance import MISSING_LINUX, NO_LINUX
    kind, st = verdict(repo, head, state_dir)
    if kind != 'pass':
        return rows
    passed = f'local tests passed on {head[:8]}: {summary(st)}'
    out = []
    for name, ok, why in rows:
        if not name.startswith('5 ') or ok:
            out.append((name, ok, why))
            continue
        text = why or ''
        m = LINUX_PART.match(text)
        if text.startswith(NO_LINUX) or MISSING_LINUX.match(text) or (m and not m.group(2)):
            out.append((name, True, passed))
        elif m:
            out.append((name, False, passed + m.group(2)))
        else:
            out.append((name, ok, why))
    return out


def start(repo: str, pr: int, head: str, branch: str = '',
          state_dir: Path | None = None, spawn=None, rerun_before: float | None = None,
          job: str = '', limit: int | None = None) -> dict:
    """Start a detached local test run for (repo, head), unless one runs or has finished.
    The check and the spawn hold the state lock: two callers (the Merging step and the Ready
    merge) start one run, not two. A run that ended in a setup error (tangentswarm #712) is
    started again only setup_retry_s() after it finished: the fix is on the host, not in the PR.
    rerun_before (tangentswarm #755): a failed run is started again when it finished before this
    time (the PR entered the Merging place again after it). The check is made under the lock
    on the record as it is now, so two callers with the same time start one new run, and a
    run that finished after that time is kept.
    job (tangentswarm #839): a scheduled run (scheduledci.JOBS), with a state_dir of its own and
    limit seconds of test execution. It runs again on a head that has a finished record."""
    d = repo_dir(repo, state_dir)
    d.mkdir(parents=True, exist_ok=True)
    with _state_lock(repo, state_dir):
        kind, cur = _verdict(repo, head, state_dir, None)
        if kind == 'running' and cur:
            return cur
        if kind == 'pass' and cur and not job:
            return cur
        if kind == 'fail' and cur and not job and not stale_fail(cur, rerun_before):
            return cur
        if not job and kind == 'error' and cur and time.time() - (cur.get('finished') or 0) < retry_after_s(cur):
            return cur
        stamp = time.strftime('%Y%m%d-%H%M%S', time.gmtime())
        log_path = d / f'{head[:8]}-{stamp}.log'
        st = {
            'repo': repo, 'pr': int(pr), 'head': head, 'branch': branch or '',
            'status': 'running', 'pid': None, 'started': int(time.time()),
            'groups': [], 'current_group': 'starting', 'log': str(log_path),
            'exec_clock': 1,  # tangentswarm #737: timeout_s() counts execution, not waits
            # tangentswarm #772: the dead runners in a row before this run (retry_after_s)
            'gone_retries': _gone_retries(cur) + 1 if kind == 'error' and runner_gone(cur) else 0,
        }
        if job:
            st.update(job=job, limit_s=limit)
        write_state(repo, head, st, state_dir)
        cmd = [
            sys.executable, '-m', 'tangentswarm.localtests', 'run',
            '--repo', repo, '--pr', str(pr), '--head', head,
            '--branch', branch or '', '--log', str(log_path),
            '--state-dir', str(state_dir or STATE_DIR),
        ] + (['--job', job] if job else [])
        env = dict(os.environ)
        src_root = str(Path(__file__).resolve().parent.parent)  # this tangentswarm checkout
        pp = env.get('PYTHONPATH', '')
        if src_root not in pp.split(':'):
            env['PYTHONPATH'] = f'{src_root}:{pp}' if pp else src_root
        cmd = own_scope(cmd, repo, head, env)
        try:
            with open(log_path, 'ab') as lf:
                proc = (spawn or subprocess.Popen)(
                    cmd, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT,
                    start_new_session=True, env=env)
        except Exception as e:  # record the outcome: no runner, so no 'running' record (#752: 'error')
            st.update(status='error', finished=int(time.time()),
                      error=f'local test runner did not start: {type(e).__name__}: {e}')
            suiteprogress.close(st.get('suites'), suiteprogress.ERROR, time.time())  # #799
            write_state(repo, head, st, state_dir)
            return st
        st['pid'] = proc.pid
        write_state(repo, head, st, state_dir)
    return st


_SCOPE_PROBE: dict = {}  # XDG_RUNTIME_DIR -> did a probe scope work (once per process)


def scope_ok(env: dict) -> bool:
    """True when a user systemd manager can take a transient scope (tests set this False). A
    cheap bus probe, then one real probe scope per process: when systemd-run cannot make a
    scope, the runner starts plainly instead of dying at once on each retry."""
    if not testslot.user_bus_ok(env):
        return False
    key = env.get('XDG_RUNTIME_DIR', '')
    if key not in _SCOPE_PROBE:
        try:
            r = subprocess.run(['systemd-run', '--user', '--quiet', '--scope', '--collect', '--', 'true'],
                               env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=15)
            _SCOPE_PROBE[key] = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            _SCOPE_PROBE[key] = False
    return _SCOPE_PROBE[key]


def own_scope(cmd: list, repo: str, head: str, env: dict) -> list:
    """tangentswarm #772: cmd in a transient systemd scope of its own, so a restart of
    swarm-promoted (whose cgroup the caller is in) does not kill an in-flight run. systemd-run
    --scope execs cmd in place: the pid start() records is still the runner's, and its process
    group (start_new_session) is still the one _verdict() and end_run() kill. With no usable
    user bus, cmd runs as before. env gets XDG_RUNTIME_DIR, which systemd-run --user needs."""
    env.setdefault('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')
    if not scope_ok(env):
        return cmd
    name = re.sub(r'[^A-Za-z0-9_.-]+', '-', f'{slug(repo)}-{head[:12]}')
    unit = f'{RUNNER_UNIT_PREFIX}{name}-{uuid.uuid4().hex[:8]}'
    return ['systemd-run', '--user', '--quiet', '--scope', '--collect', '--expand-environment=no',
            f'--unit={unit}', '--', *cmd]


# ---------------------------------------------------------------- the runner

def _load_mem_snapshot() -> tuple[str, str]:
    try:
        load = ' '.join(Path('/proc/loadavg').read_text().strip().split()[:3])
    except OSError:
        load = '?'
    try:
        r = subprocess.run(['free', '-m'], capture_output=True, text=True, timeout=5)
        lines = r.stdout.splitlines()
        mem = ' '.join(lines[1].split()[:7]) if len(lines) > 1 else '?'
        swap = ' '.join(lines[2].split()[:4]) if len(lines) > 2 else ''
        mem_str = f'{mem} | {swap}'.strip(' |')
    except Exception:
        mem_str = '?'
    return load, mem_str


def _use_lockfile_node_modules(wt: Path, log_fp) -> None:
    """Point the test worktree at node_modules installed from its own package-lock.json."""
    _link_lockfile_modules(wt, wt, '', log_fp)
    for sub in NESTED_PACKAGES:
        if (wt / sub / 'package-lock.json').exists():
            _link_lockfile_modules(wt / sub, wt, sub, log_fp)


def _link_lockfile_modules(pkg: Path, wt: Path, sub: str, log_fp) -> None:
    lock = pkg / 'package-lock.json'
    if not lock.exists():
        if not sub:
            return  # no npm package at the root: nothing to install
        raise RuntimeError(f'no package-lock.json in {pkg}')
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()[:16]
    prefix = (sub.replace('/', '-') + '-') if sub else ''
    cache = DEPS_DIR / f'{prefix}{digest}'
    marker = cache / '.installed'
    with _flock(DEPS_DIR / f'.{prefix}{digest}.lock'):  # one npm ci per lockfile at a time
        if not marker.exists():
            cache.mkdir(parents=True, exist_ok=True)
            for name in ('package.json', 'package-lock.json'):
                (cache / name).write_bytes((pkg / name).read_bytes())
            vendor = pkg / 'vendor'
            if vendor.is_dir():
                dest = cache / 'vendor'
                dest.mkdir(exist_ok=True)
                for src in vendor.iterdir():
                    if src.is_file():
                        (dest / src.name).write_bytes(src.read_bytes())
            log_fp.write(f'local tests: npm ci for lockfile {digest}\n')
            log_fp.flush()
            argv = ['npm', 'ci', '--no-audit', '--no-fund']
            subprocess.run(([str(TEST_SLOT)] if TEST_SLOT.exists() else []) + argv, env=slot_env(),
                           cwd=cache, stdout=log_fp, stderr=subprocess.STDOUT, check=True)
            marker.write_text(digest + '\n')  # only after npm ci succeeded
    _link_modules(pkg / 'node_modules', cache / 'node_modules')


def _link_modules(nm: Path, target: Path) -> None:
    """Make nm a link to target. A link to another install is replaced, a real directory never."""
    if nm.is_symlink() or nm.exists():
        if nm.is_symlink() and nm.resolve() == target.resolve():
            return
        if nm.is_symlink() or nm.is_file():
            nm.unlink()
        else:
            raise RuntimeError(f'{nm} is a real directory; not replacing it')
    nm.symlink_to(target)


def _use_unlocked(wt: Path, groups, log_fp) -> None:
    """tangentswarm #838: node_modules for the selected groups that run in UNLOCKED_PACKAGES. A
    package whose lockfile is tracked by now gets npm ci from it, as the nested packages do."""
    for sub in UNLOCKED_PACKAGES:
        if any(g.cwd == sub for g in groups):
            if (wt / sub / 'package-lock.json').exists():
                _link_lockfile_modules(wt / sub, wt, sub, log_fp)
            else:
                _link_unlocked_modules(wt / sub, sub, log_fp)


def _link_unlocked_modules(pkg: Path, sub: str, log_fp) -> None:
    """Point pkg/node_modules at a cached npm install of its package.json. The key has the Node
    version too: a native module (better-sqlite3) fits only the Node that installed it. A
    failed install is a SetupError, and it leaves no marker, so the next run installs again."""
    try:
        node = subprocess.run(['node', '--version'], capture_output=True, text=True, check=True).stdout.strip()
        digest = hashlib.sha256(node.encode() + b'\0' + (pkg / 'package.json').read_bytes()).hexdigest()[:16]
        name = f"{sub.replace('/', '-')}-unlocked-{digest}"
        cache = DEPS_DIR / name
        marker = cache / '.installed'
        with _flock(DEPS_DIR / f'.{name}.lock'):  # one npm install per digest at a time
            if not marker.exists():
                shutil.rmtree(cache, ignore_errors=True)  # an install that failed halfway
                cache.mkdir(parents=True)
                shutil.copy(pkg / 'package.json', cache / 'package.json')
                print(f'local tests: npm install for {sub}/package.json {digest}', file=log_fp, flush=True)
                subprocess.run(([str(TEST_SLOT)] if TEST_SLOT.exists() else [])
                               + ['npm', 'install', '--no-audit', '--no-fund'], env=slot_env(), cwd=cache,
                               stdout=log_fp, stderr=subprocess.STDOUT, check=True)
                marker.write_text(digest + '\n')  # only after npm install succeeded
    except (OSError, subprocess.CalledProcessError) as e:
        raise SetupError(f'the npm packages of {sub} could not be installed: {type(e).__name__}: {e}') from e
    _link_modules(pkg / 'node_modules', cache / 'node_modules')


def _base_python() -> str:
    """The Python that builds the runner venv ([staging_tests] python, default python3)."""
    v = str(config.get('staging_tests', 'python', default='python3'))
    found = shutil.which(os.path.expanduser(v))
    if not found:
        raise SetupError(f'no Python {v!r} on this host to build the test venv')
    return found


REQ_INCLUDE = re.compile(r'^\s*(?:-r|-c|--requirement|--constraint)(?:\s*=\s*|\s+|(?=\S))(\S+)')


def _req_lines(text: str) -> list[str]:
    """The logical lines of a requirements file, as pip's req_file.preprocess reads them: a
    line that ends in a backslash goes on with the next line (Codex on PR #725), and a comment
    ('#' at the start or after whitespace) is removed."""
    out, cur = [], ''
    for raw in text.splitlines():
        if raw.endswith('\\') and not re.match(r'^\s*#', raw):
            cur += raw[:-1] + ' '
            continue
        out.append(cur + raw)
        cur = ''
    if cur:
        out.append(cur)
    return [re.sub(r'(^|\s+)#.*$', '', line) for line in out]


def _hash_requirements(f: Path, h, seen: set) -> None:
    """Hash a requirements file and every file it includes (-r, -c, --requirement,
    --constraint; relative to the including file, as pip reads them), so a change in a nested
    file builds a new venv (Codex on PR #725). A missing included file is a SetupError."""
    key = os.path.realpath(f)
    if key in seen:
        return
    seen.add(key)
    try:
        data = f.read_bytes()
    except OSError as e:
        raise SetupError(f'the requirements file {f} of the test venv cannot be read: {e}') from e
    h.update(b'\0' + str(f).encode() + b'\0' + data)
    for line in _req_lines(data.decode(errors='replace')):
        m = REQ_INCLUDE.match(line)
        if m and '://' not in m.group(1):
            _hash_requirements(f.parent / os.path.expanduser(m.group(1)), h, seen)


def _runner_venv(repo: str, wt: Path, reqs: tuple, log_fp) -> Path:
    """tangentswarm #712: the runner's own venv with reqs installed, in DEPS_DIR and keyed by
    the digest of the base Python, the entries and the requirements files at the head (one
    build per digest, under a lock; the marker is written only after every step succeeded).
    Any failure is a SetupError, and a half-built venv is removed before the next try."""
    base = _base_python()
    h = hashlib.sha256(os.path.realpath(base).encode())
    args, seen = [], set()
    for r in reqs:
        h.update(b'\0' + r.encode())
        if r.startswith('-r'):
            rel = r[2:].strip()
            f = wt / rel
            if not f.is_file():
                raise SetupError(f'the requirements file {rel} of the test venv is not in the head')
            _hash_requirements(f, h, seen)
            args += ['-r', str(f)]
        else:
            args.append(r)
    digest = h.hexdigest()[:16]
    venv = DEPS_DIR / f'venv-{digest}'
    marker = venv / '.installed'
    py = venv / 'bin/python'
    slot = [str(TEST_SLOT)] if TEST_SLOT.exists() else []
    with _flock(DEPS_DIR / f'.venv-{digest}.lock'):  # one build per digest at a time
        if marker.exists():
            return venv
        if venv.exists() or venv.is_symlink():  # a build that failed halfway
            shutil.rmtree(venv, ignore_errors=True)
        log_fp.write(f'local tests: building the test venv {venv.name}: pip install {" ".join(reqs)}\n')
        log_fp.flush()
        steps = [[base, '-m', 'venv', str(venv)],
                 slot + [str(py), '-m', 'pip', 'install', '-q', *args]]
        try:
            for argv in steps:
                subprocess.run(argv, cwd=wt, env=slot_env(), stdout=log_fp, stderr=subprocess.STDOUT,
                               check=True)
            if (venv / 'bin/playwright').exists():  # rs.yml: python -m playwright install chromium
                subprocess.run(slot + [str(py), '-m', 'playwright', 'install', 'chromium'], env=slot_env(),
                               cwd=wt, stdout=log_fp, stderr=subprocess.STDOUT, check=True)
        except (OSError, subprocess.CalledProcessError) as e:
            raise SetupError(f'the test venv {venv.name} could not be built: {type(e).__name__}: {e}') from e
        marker.write_text(digest + '\n')  # only after every step succeeded
    return venv


def _venv(repo: str, src: Path, wt: Path, log_fp) -> Path | None:
    """The venv of the test worktree: [staging_tests] venv, else the runner's own venv when the
    repo has python requirements (tangentswarm #712), else <checkout>/.venv, else None. It never
    borrows the .venv of a worker tree ~/ver/<name>.<slug>: that venv lacks test packages."""
    v = _per_repo('venv', repo)
    if v:
        p = Path(os.path.expanduser(str(v)))
        if not p.exists():
            raise SetupError(f'[staging_tests] venv {p} does not exist')
        return p
    reqs = py_requirements(repo)
    if reqs:
        return _runner_venv(repo, wt, reqs, log_fp)
    if (src / '.venv').exists():
        return src / '.venv'
    return None


def _link_venv(link: Path, target: Path | None) -> None:
    """Point <worktree>/.venv at target. A link that an older runner made to another venv (a
    worker's, tangentswarm #712) is replaced; a real directory is never removed."""
    if link.is_symlink():
        if target is not None and os.readlink(link) == str(target):
            return
        link.unlink()
    elif link.exists():
        raise SetupError(f'{link} is a real directory; not replacing it')
    if target is not None:
        link.symlink_to(target)


def _fetch(src: Path, log_fp, *refs: str) -> subprocess.CompletedProcess:
    """git fetch origin [refs] in the shared clone src, with its output in the run's log. A fetch
    that lost a ref-lock race to another worktree runs again (tangentswarm #916)."""
    def run():
        r = subprocess.run(['git', '-C', str(src), 'fetch', 'origin', *refs],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
        log_fp.write(r.stdout)
        log_fp.flush()
        return r
    return fetchretry.process(run)


def _prepare_worktree(repo: str, head: str, branch: str, log_fp) -> Path:
    src = checkout(repo)
    wt = worktree(repo)
    has = subprocess.run(['git', '-C', str(src), 'cat-file', '-e', f'{head}^{{commit}}'],
                         capture_output=True)
    if has.returncode != 0:
        r = _fetch(src, log_fp, *([branch] if branch else []))
        if r.returncode != 0:
            _fetch(src, log_fp).check_returncode()
    # Keep origin/main fresh for the merge base of scripts/affected-tests.
    _fetch(src, log_fp, 'main')
    if not (wt / '.git').exists():
        wt.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', '-C', str(src), 'worktree', 'add', '--detach', str(wt), head],
                       stdout=log_fp, stderr=subprocess.STDOUT, check=True)
    else:
        subprocess.run(['git', '-C', str(wt), 'checkout', '--detach', '--force', head],
                       stdout=log_fp, stderr=subprocess.STDOUT, check=True)
        excl = []
        for p in ('node_modules', '.venv', *(f'{s}/node_modules' for s in NESTED_PACKAGES + UNLOCKED_PACKAGES)):
            excl += ['-e', p]
        subprocess.run(['git', '-C', str(wt), 'clean', '-fd', *excl],
                       stdout=log_fp, stderr=subprocess.STDOUT, check=True)
    # tangentswarm #795: the final tests run on the head merged onto main. Merge before the
    # dependencies are picked (Codex on PR #797): main can change package-lock.json or the
    # Python requirements, and the tests must run with the merged tree's packages.
    MERGED_MAIN[str(wt)] = merge_main(wt, log_fp)
    # Install this commit's lockfile, the way GitHub web.yml runs npm ci. The checkout's own
    # node_modules can hold older packages.
    _use_lockfile_node_modules(wt, log_fp)
    _link_venv(wt / '.venv', _venv(repo, src, wt, log_fp))
    return wt


# tangentswarm #795 (Michal 2026-12-20 2:55 PM ET): "running the final tests after we're on the
# merge branch". The Merging step tests the head merged onto the current origin/main, not the
# bare head. A head that does not merge cleanly fails the run (the PR goes back to its worker).
MAIN_REF = 'origin/main'
MERGED_MAIN: dict = {}  # worktree path -> the sha of MAIN_REF that _prepare_worktree merged in
MERGE_CONFLICT = 'the head does not merge cleanly onto'


def merge_main(wt: Path, log_fp, ref: str = MAIN_REF) -> str:
    """Merge ref into the detached test worktree wt (a merge commit that no branch keeps).
    Returns the sha of ref that the tests run on. A conflict aborts the merge and raises
    RuntimeError (the run fails: the PR, not the host, must fix it)."""
    base = subprocess.run(['git', '-C', str(wt), 'rev-parse', '--verify', f'{ref}^{{commit}}'],
                          capture_output=True, text=True)
    if base.returncode != 0:
        raise SetupError(f"{ref} is not known in the test worktree")
    sha = base.stdout.strip()
    r = subprocess.run(['git', '-C', str(wt), '-c', 'user.name=swarm-localtests',
                        '-c', 'user.email=swarm-localtests@localhost', 'merge', '--no-edit', '--no-ff',
                        '-m', f'localtests: merge {ref} for the final tests', sha],
                       stdout=log_fp, stderr=subprocess.STDOUT)
    if r.returncode != 0:
        subprocess.run(['git', '-C', str(wt), 'merge', '--abort'], stdout=log_fp, stderr=subprocess.STDOUT)
        raise RuntimeError(f"{MERGE_CONFLICT} {ref} ({sha[:8]}): update the branch onto main")
    print(f"merged {ref} {sha[:8]} into the test worktree", file=log_fp, flush=True)
    return sha


def _load_affected_tests(wt: Path):
    script = wt / RUNNER_SCRIPT
    loader = SourceFileLoader('affected_tests', str(script))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def pick_groups(repo: str, groups: list) -> tuple[list, list]:
    """(groups to run, names skipped) by the repo's suites setting."""
    want = suites(repo)
    if want is None:
        return list(groups), []
    return [g for g in groups if g.name in want], [g.name for g in groups if g.name not in want]


def full_vitest(argv) -> bool:
    """tangentswarm #918: True for a command that runs the whole Vitest suite of the repo: `npm run
    test:run` or `vitest run` with no test file or folder. A run with a --config of its own is the
    small suite of one package."""
    argv = [str(a) for a in argv]
    for head in (['npm', 'run', 'test:run'], ['npx', 'vitest', 'run'], ['npx', 'vitest']):
        if argv[:len(head)] == head:
            rest = argv[len(head):]
            # a number is the value of a flag (--maxWorkers 1), not a file
            return not any(a.startswith('--config') or not (a.startswith('-') or a.isdigit()) for a in rest)
    return False


def unit_vitest(mod, wt: Path, paths) -> list:
    """The bounded Vitest selection that replaces the whole suite: the unit-core suite of the
    repo's scripts/test-suites (the `named` module of scripts/affected-tests) and the changed test
    files. [] when the scripts do not have it."""
    named = getattr(mod, 'named', None)
    try:
        core = list(named.vitest_files(named.CORE, wt))
        changed = [p for p in paths if mod.vitest_test(p) and (wt / p).is_file()]
    except Exception:  # an older or changed script: the caller skips the group with a note
        return []
    return sorted({*core, *changed})


def unit_groups(repo: str, groups: list, mod, wt: Path, paths) -> tuple[list, list, dict]:
    """tangentswarm #918: the run of a PR has unit tests only; the full CI of main runs the rest.
    Returns (groups to run, notes, {name of a dropped group: why}). The groups of full_only() are
    dropped, and the whole Vitest suite becomes unit_vitest(), or is dropped when that is empty.
    platform's own plan is bounded already (platform #1365). This holds also for a script that is
    not."""
    only = full_only(repo)
    out, notes, dropped = [], [], {}
    for g in groups:
        if g.name in only:
            dropped[g.name] = suiteprogress.FULL_ONLY
            notes.append(f'{g.name}: runs in the full CI of main only, not for a PR')
        elif full_vitest(g.argv):
            files = unit_vitest(mod, wt, paths)
            if files:
                g = copy.copy(g)
                g.argv = ['npx', 'vitest', 'run', '--maxWorkers=1', '--no-file-parallelism', *files]
                out.append(g)
                notes.append(f'{g.name}: {len(files)} unit test files instead of the whole Vitest suite, '
                             'which runs in the full CI of main')
            else:
                dropped[g.name] = suiteprogress.FULL_ONLY
                notes.append(f'{g.name}: skipped. The plan is the whole Vitest suite, which runs in the full CI '
                             'of main only, and the repo has no bounded unit selection')
        else:
            out.append(g)
    return out, notes, dropped


def add_postgres_groups(repo: str, groups: list) -> list:
    """tangentswarm #838: groups with a Postgres copy after each group of postgres_groups(). The
    copy runs the same command under testpg.py. The first group gets an empty variable, so it
    runs on SQLite whatever the runner's own environment has. A repo whose
    scripts/affected-tests makes the Postgres group itself keeps its own groups."""
    table = postgres_groups(repo)
    names = {g.name for g in groups}
    out = []
    for g in groups:
        name, var = table.get(g.name, (None, None))
        if name is None or name in names:
            out.append(g)
            continue
        lite, pg = copy.copy(g), copy.copy(g)
        lite.env = {**g.env, var: ''}
        pg.name = name
        pg.argv = [sys.executable, '-I', str(Path(testpg.__file__).resolve()), '--bin', str(postgres_bin()),
                   '--root', str(STATE_ROOT / 'local-pg'), '--env', var, '--', *g.argv]
        out += [lite, pg]
    return out


def postgres_group(repo: str, name: str) -> bool:
    return any(name == pg for pg, _var in postgres_groups(repo).values())


def postgres_setup_error(text: str) -> str | None:
    """The reason of testpg.py when its server failed, from the output of a Postgres group."""
    lines = [x for x in text.splitlines() if x.startswith(testpg.SETUP_MARK)]
    return lines[-1][len(testpg.SETUP_MARK):] if lines else None


def _append_tsv(st: dict, d: Path) -> None:
    ts_utc = time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(st.get('finished') or time.time()))
    groups_s = ','.join(g['name'] for g in st.get('groups') or []) or 'none'
    line = '\t'.join([
        ts_utc, st.get('repo') or '', f"#{st.get('pr')}", (st.get('head') or '')[:8],
        st.get('branch') or '', st.get('status') or '?', f"{st.get('duration_s', 0):.1f}s",
        groups_s, st.get('load_before') or '', st.get('load_after') or '', st.get('log') or '',
    ]) + '\n'
    with open(d / 'results.tsv', 'a') as f:
        f.write(line)


def _wake_cascade(repo: str, pr: int, status: str) -> None:
    try:
        from . import advance
        advance.flag_rerun(by=f'localtests {repo}#{pr} {status}')
        advance.queue_cascade()
    except Exception:
        pass


VITEST_FAILED_FILE = re.compile(r'^\s*\u276f\s+(\S+\.(?:test|spec)\.[cm]?[jt]sx?)\s+\(', re.M)


def vitest_failed_files(log_text: str) -> list[str]:
    """The test files a vitest run reports as failed (the lines with the U+276F marker)."""
    return sorted(set(VITEST_FAILED_FILE.findall(re.sub(r'\x1b\[[0-9;]*m', '', log_text))))


VITEST_RPC_TIMEOUT = re.compile(r'^\s*Error: \[vitest-worker\]: Timeout calling "onTaskUpdate"', re.M)


def vitest_rpc_timeout_only(log_text: str) -> bool:
    """tangentswarm #755: True when a failed vitest run passed every test file and every test,
    and each of its errors is the vitest worker RPC timeout (Timeout calling "onTaskUpdate").
    That is a host error, not a failure of the PR. The last summary of log_text counts."""
    t = re.sub(r'\x1b\[[0-9;]*m', '', log_text)
    files = re.findall(r'^\s*Test Files\s+(.*)$', t, re.M)
    tests = re.findall(r'^\s*Tests\s+(.*)$', t, re.M)
    errs = re.findall(r'^\s*Errors\s+(\d+) errors?\b', t, re.M)
    if not files or not tests or not errs:
        return False
    for line in (files[-1], tests[-1]):
        if 'fail' in line or not re.match(r'\d+ passed\b', line.strip()):
            return False
    n = int(errs[-1])
    return n >= 1 and len(VITEST_RPC_TIMEOUT.findall(t)) == n


MISSING_MODULE = re.compile(r"ModuleNotFoundError: No module named '([A-Za-z_][\w.]*)'")


def missing_modules(log_text: str) -> list[str]:
    """The full names of the modules a Python test run could not import."""
    return sorted(set(MISSING_MODULE.findall(log_text)))


def _importable(py: str, names: list, cwd: Path) -> set:
    """The names of names that the test interpreter py finds (importlib.util.find_spec). A
    probe that fails counts every name as importable: then nothing is a setup error."""
    code = ('import importlib.util, json, sys\n'
            'out = []\n'
            'for n in sys.argv[1:]:\n'
            '    try:\n'
            '        if importlib.util.find_spec(n) is not None: out.append(n)\n'
            '    except Exception: pass\n'
            'print(json.dumps(out))\n')
    try:
        r = subprocess.run([py, '-c', code, *names], cwd=cwd, capture_output=True, text=True, timeout=60)
        return set(json.loads(r.stdout)) if r.returncode == 0 else set(names)
    except (OSError, subprocess.SubprocessError, ValueError):
        return set(names)


def _repo_modules(wt: Path) -> set:
    """The names a module of the repo can have, at the head and on origin/main: each
    directory and each .py file stem. A module the head deleted is still the repo's."""
    names = set()
    for argv in (['git', '-C', str(wt), 'ls-files'],
                 ['git', '-C', str(wt), 'ls-tree', '-r', '--name-only', 'origin/main']):
        try:
            out = subprocess.run(argv, capture_output=True, text=True, timeout=60).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        for path in out.splitlines():
            *dirs, leaf = path.split('/')
            names.update(dirs)
            if leaf.endswith('.py'):
                names.add(leaf[:-3])
    return names


def setup_gap(log_text: str, wt: Path, py: str | None = None) -> list[str]:
    """tangentswarm #712: the missing modules of a failed group that are test packages the
    runner venv lacks, so the PR did not cause them. A name counts only when it is a top-level
    name (Python names the first missing part, so 'pkg.sub' means pkg was found: a bad import
    of the PR; Codex on PR #725), it is not a module of the repo, and the test interpreter py
    really cannot find it."""
    cand = [m for m in missing_modules(log_text) if '.' not in m]
    if not cand:
        return []
    ours = _repo_modules(wt)
    cand = [m for m in cand if m not in ours]
    if not cand:
        return []
    found = _importable(py or 'python3', cand, wt)
    return [m for m in cand if m not in found]


# ---------------------------------------------------------------- leftover processes (#763)
#
# tangentswarm #763: a failed mna serve test left its detached driver (setsid) and its browser
# (in a systemd scope of its own) running for 8 hours, and the host's test-slot did not kill
# them. Every later run shares the mna test home under CARGO_TARGET_DIR, so its mna tests failed
# with 'session "serve-avo" is already running'. The runner now ends what each group started,
# clears leftover mna sessions before each group, and reads such a failure as a host error.

RUN_TAG = 'SWARM_LOCALTESTS_RUN'  # every group of one run carries RUN_TAG=<the run's tag>
LEFTOVER_SESSION_RE = re.compile(r'session "[^"]+" is already running \(pid (\d+)')


def _environ(pid_dir: Path) -> list[bytes]:
    try:
        return (pid_dir / 'environ').read_bytes().split(b'\0')
    except OSError:
        return []


def end_run(run_tag: str | None, proc: Path = Path('/proc'), kill=None, grace: float = 2.0,
            ) -> tuple[list[int], list[int]]:
    """Kill every process that carries RUN_TAG=run_tag: what the groups of one run started, also
    a detached driver or a browser that left the process group or moved to its own scope.
    Returns (the pids signalled, the pids still there after the kill)."""
    if not run_tag:  # a record written before #763 has no tag
        return [], []
    kill = kill or testslot.kill_job
    killed = kill(run_tag, False, proc=proc, tag=RUN_TAG, grace=grace)
    return list(killed), testslot.tagged(run_tag, proc, RUN_TAG)


def group_tag(run_tag: str, name: str) -> str:
    """tangentswarm #803: the run tag of one group of a run, so ending it never kills a sibling."""
    return f"{run_tag}-{re.sub(r'[^A-Za-z0-9_.-]+', '-', name)}"


def end_all(st: dict | None) -> tuple[list[int], list[int]]:
    """tangentswarm #803: end every process of a whole run: its run tag (a record written before
    #803, or a process that a step outside the groups started) and each group tag it recorded."""
    st = st or {}
    killed, left = [], []
    tags = [st.get('run_tag'), *(st.get('group_tags') or [])]
    for tag in dict.fromkeys(t for t in tags if t):
        k, l = end_run(tag)
        killed += k
        left += l
    return killed, left


def _has_tag(pid: int, tags, proc: Path = Path('/proc')) -> bool:
    want = {f'{RUN_TAG}={t}'.encode() for t in tags}
    return any(item in want for item in _environ(proc / str(pid)))


def session_pids(target: Path, proc: Path = Path('/proc')) -> list[int]:
    """The pids of mna session processes in a test home under target/tmp: the driver sets
    TMPDIR=<MNA_HOME>/sessions/<name>/tmp, and its browser inherits it."""
    root = Path(os.path.realpath(target / 'tmp'))
    me = os.getpid()
    out = []
    for d in proc.iterdir() if proc.is_dir() else ():
        if not d.name.isdigit() or int(d.name) == me:
            continue
        for item in _environ(d):
            if not item.startswith(b'TMPDIR='):
                continue
            v = Path(os.path.realpath(os.fsdecode(item[len(b'TMPDIR='):]) or '/'))
            try:
                parts = v.relative_to(root).parts
            except ValueError:
                break
            if len(parts) == 4 and parts[1] == 'sessions' and parts[3] == 'tmp':
                out.append(int(d.name))
            break
    return out


def clear_sessions(target: str | None, proc: Path = Path('/proc'), kill=None, grace: float = 2.0,
                   keep=()) -> tuple[list[int], list[int]]:
    """Kill the leftover mna sessions in the test homes under target/tmp before a group starts.
    One runner at a time holds runner.lock, so a live one there is left from an earlier run.
    keep (tangentswarm #803): the run tags of the sibling groups that run now; their sessions
    are not leftovers and stay. Returns (the pids signalled, the pids still there after the kill)."""
    if not target:
        return [], []
    kill = kill or testslot.kill_job
    t = Path(target)

    def find():
        return [p for p in session_pids(t, proc) if not (keep and _has_tag(p, keep, proc))]
    killed = kill('', False, proc=proc, grace=grace, find=find)
    return list(killed), find()


def _started_at(pid: int, proc: Path = Path('/proc')) -> float | None:
    """The epoch time at which process pid started, or None when it is gone."""
    try:
        stat = (proc / str(pid) / 'stat').read_text()
        ticks = int(stat.rsplit(')', 1)[1].split()[19])
        btime = next(int(line.split()[1]) for line in (proc / 'stat').read_text().splitlines()
                     if line.startswith('btime '))
        return btime + ticks / os.sysconf('SC_CLK_TCK')
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def leftover_session(log_text: str, before: float, cleared=(), proc: Path = Path('/proc'),
                     ) -> int | None:
    """tangentswarm #763: the pid of an mna session that a group failed on ('session ... is
    already running (pid N') when that session was left by an earlier run: a pid that
    clear_sessions() found, or a process that started before the group did. None otherwise:
    a session that the group itself started twice is the PR's failure."""
    for m in LEFTOVER_SESSION_RE.finditer(log_text):
        pid = int(m.group(1))
        if pid in cleared:
            return pid
        t = _started_at(pid, proc)
        if t is not None and t < before:
            return pid
    return None


# ---------------------------------------------------------------- per-suite progress (#799)

PROGRESS_TICK_S = 2.0  # how often the runner reads a running group's output for its counts


def all_suites(mod) -> list:
    """Every group that the repo's scripts/affected-tests defines (its suites() table), or []
    when the script has no such table."""
    fn = getattr(mod, 'suites', None)
    if not callable(fn):
        return []
    try:
        table = fn('python3')
    except Exception:
        return []
    return [str(k) for k in table] if isinstance(table, dict) else []


def _suite_error(st: dict) -> None:
    """The run stopped on a runner error in its current group: that suite ends as 'error' (a
    group whose failure was the host's, #755, #763, or one that never got to run)."""
    e = suiteprogress.find(st.get('suites') or [], st.get('current_group') or '')
    if e and e.get('status') in (suiteprogress.QUEUED, suiteprogress.RUNNING, suiteprogress.FAILED):
        suiteprogress.end(e, suiteprogress.ERROR, time.time())


class Progress:
    """tangentswarm #799: while one group runs, read its new output from the run log every
    PROGRESS_TICK_S seconds, count its tests (suiteprogress.Counter) and save the record when the
    counts changed. It reads only the bytes after its last read, in a thread of its own, so the
    tests do not wait for it. The thread ends (and reads once more) when the block ends; the
    record is changed by nobody else while the block runs."""

    def __init__(self, log_path, offset: int, e: dict, save, tick: float | None = None, lock=None):
        self.path, self.pos, self.e, self.save = str(log_path), offset, e, save
        # #803: with groups at once, the record is shared; lock covers each change and save
        self.lock = lock or contextlib.nullcontext()
        self.tick = PROGRESS_TICK_S if tick is None else tick
        self.counter = suiteprogress.Counter()
        self.dec = codecs.getincrementaldecoder('utf-8')(errors='replace')
        self.halt = threading.Event()
        self.th = threading.Thread(target=self._loop, name='localtests-progress', daemon=True)

    def poll(self) -> bool:
        with open(self.path, 'rb') as f:
            f.seek(self.pos)
            data = f.read()
        self.pos += len(data)
        self.counter.feed(self.dec.decode(data))
        return self.counter.apply(self.e)

    def _loop(self):
        while not self.halt.wait(self.tick):
            try:
                with self.lock:
                    if self.poll():
                        self.save()
            except Exception:  # the counts are only shown: they never stop a run
                pass

    def __enter__(self):
        self.th.start()
        return self

    def __exit__(self, *exc):
        self.halt.set()
        self.th.join()
        try:
            with self.lock:
                self.poll()
        except Exception:
            pass
        return False


class GroupCanceled(Exception):
    """The runner stopped while this group was about to start a command (#803)."""


def _run_group(g, argv: list, env: dict, cwd: Path, out_path: Path, slot: list, workers: int,
               tag: str, cancel: threading.Event | None = None) -> dict:
    """tangentswarm #803: run one group (in a thread of its own when groups run at once). Its
    output goes to out_path, a file of its own, so two groups do not mix their lines. At its
    end every process that carries its run tag is ended, on pass, fail or error (#763).
    Returns its result; an exception is returned in 'exc', never raised."""
    res = {'name': g.name, 'rc': None, 'text': '', 'exc': None, 'ended': [], 'stuck': []}
    cancel = cancel or threading.Event()
    try:
        with open(out_path, 'w') as out:
            if cancel.is_set():  # Codex on PR #805: no command after the runner stopped
                raise GroupCanceled(g.name)
            r = subprocess.run(slot + argv, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT)
            rc = r.returncode
            text = ''
            if rc != 0:
                out.flush()
                text = Path(out_path).read_text(errors='replace')
            if rc != 0 and g.name == 'vitest':
                # A flaky vitest file gets one serial retry, like a GitHub re-run.
                failed_files = vitest_failed_files(text)
                if failed_files:
                    print(f"--- [vitest] retrying failed files once: {failed_files} ---", file=out, flush=True)
                    if cancel.is_set():
                        raise GroupCanceled(g.name)
                    retry = subprocess.run(slot + retry_argv(failed_files, workers), cwd=cwd, env=env,
                                           stdout=out, stderr=subprocess.STDOUT)
                    print(f"--- [vitest] retry exit={retry.returncode} ---", file=out, flush=True)
                    if retry.returncode == 0:
                        rc = 0
            res['rc'], res['text'] = rc, text
    except BaseException as e:  # noqa: BLE001 - the main thread decides (run_once)
        res['exc'] = e
    finally:
        # #763: on pass, fail or error, nothing the group started may outlive it. #803: only
        # this group's tag, so a sibling group that still runs is not touched.
        try:
            res['ended'], res['stuck'] = end_run(tag)
        except BaseException as e:  # noqa: BLE001
            res['exc'] = res['exc'] or e
        res['t1'] = time.time()
    return res


def _run_groups(groups, st, save, log_fp, lp: Path, wt: Path, env_base: dict, slot: list,
                run_tag: str, workers: int, limit: int, floor: int, running: dict, lock=None,
                keep_going: bool = False):
    """tangentswarm #803: run the groups, up to limit at once. A second group starts only when
    MemAvailable is at least floor, and never next to a group it excludes (EXCLUSIVE). After
    a failure or an error no new group starts; the groups that run are let finish, and their
    results are recorded. running is filled with name -> run tag while a group runs (the
    caller ends them if it is interrupted). Returns (failed group, error, the first exception
    to raise). #799: each group's suite entry (st['suites']) starts, counts its tests from the
    group's own output file (Progress) and ends with the group. lock: one lock for each change
    of st and each save, shared with the Progress threads. keep_going (tangentswarm #839): a
    failed group does not stop the later ones; an exception (the runner's or the host's) does."""
    lock = lock or threading.RLock()
    progress: dict = {}  # name -> its Progress, while the group runs
    pending = list(groups)
    done: queue.Queue = queue.Queue()
    info: dict = {}
    cancel = threading.Event()
    threads: list = []
    failed_group = error = first_exc = None
    stop = False

    def show():
        st['current_group'] = ', '.join(running) or None
        st['running_groups'] = list(running)
        save()

    def launch(g):
        tag = group_tag(run_tag, g.name)
        others = list(running)
        avail = mem_available()
        # #763: a leftover mna session of an earlier run would fail this group. #803: the
        # sessions of a sibling group that runs now are not leftovers.
        cleared, left = clear_sessions(env_base.get('CARGO_TARGET_DIR'), keep=list(running.values()))
        cmd_str = g.shell()
        print(f"\n--- [{g.name}] {cmd_str} ---", file=log_fp, flush=True)
        if others:
            print(f"--- [{g.name}] runs together with {others} | MemAvailable={avail / 2 ** 30:.1f}G ---",
                  file=log_fp, flush=True)
        if cleared:
            print(f"--- [{g.name}] ended leftover mna session processes {cleared} ---", file=log_fp, flush=True)
        if left:
            raise HostError(f"leftover mna session processes {left} under "
                            f"{env_base.get('CARGO_TARGET_DIR')}/tmp did not end")
        safe = re.sub(r'[^A-Za-z0-9_.-]+', '-', g.name)
        out_path = lp.with_name(f'{lp.stem}.{safe}.out')
        events = lp.with_name(f'{lp.stem}.{safe}.slot.jsonl')
        events.write_text('')
        st.setdefault('group_tags', []).append(tag)
        st.setdefault('group_events', []).append(str(events))
        w = workers if slot else 1  # with no test-slot (no cap), the command as written
        argv = staging_argv(g.argv, w)
        env = {**env_base, **g.env, RUN_TAG: tag, SLOT_STATE_ENV: str(events)}
        t0 = time.time()
        info[g.name] = dict(g=g, cmd=cmd_str, t0=t0, cleared=cleared, events=events, out=out_path,
                            others=others, avail=avail)
        running[g.name] = tag
        suite = suiteprogress.find(st.get('suites') or [], g.name)
        if suite is None:
            suite = suiteprogress.entry(g.name)
            st.setdefault('suites', []).append(suite)
        suiteprogress.start(suite, t0)
        info[g.name]['suite'] = suite
        show()
        progress[g.name] = Progress(out_path, 0, suite, save, lock=lock).__enter__()  # #799
        th = threading.Thread(target=lambda: done.put(_run_group(g, argv, env, wt / g.cwd, out_path,
                                                                 slot, w, tag, cancel)),
                              name=f'localtests-{g.name}', daemon=True)
        threads.append((th, tag))
        th.start()

    def fill():
        nonlocal stop, first_exc
        while not stop and pending and len(running) < limit:
            g = next((x for x in pending if not exclusive(x.name, running)), None)
            if g is None:
                return
            if running:
                avail = mem_available()
                if avail < floor:
                    print(f"--- [{g.name}] waits: MemAvailable={avail / 2 ** 30:.1f}G is below "
                          f"parallel_mem_floor {floor / 2 ** 30:.1f}G; it runs after {list(running)} ---",
                          file=log_fp, flush=True)
                    return
            pending.remove(g)
            try:
                launch(g)
            except SetupError as e:
                first_exc, stop = e, True

    def finish(res):
        nonlocal stop, first_exc, failed_group, error
        name = res['name']
        running.pop(name, None)
        i = info[name]
        st.setdefault('group_ends', {})[str(i['events'])] = res['t1']  # its execution ends here
        try:
            with open(i['out'], errors='replace') as f:
                shutil.copyfileobj(f, log_fp)
            log_fp.flush()
            i['out'].unlink(missing_ok=True)
        except OSError:
            pass
        if res['ended']:
            print(f"--- [{name}] ended processes left by the group: {res['ended']} ---", file=log_fp, flush=True)
        if res['stuck']:
            print(f"--- [{name}] processes still running after the kill: {res['stuck']} ---",
                  file=log_fp, flush=True)
        suite = i['suite']
        if res['exc'] is not None:
            suiteprogress.end(suite, suiteprogress.ERROR, res['t1'])
            first_exc = first_exc or res['exc']
            stop = True
            return
        if res['stuck']:
            suiteprogress.end(suite, suiteprogress.ERROR, res['t1'])
            first_exc = first_exc or HostError(f"processes {res['stuck']} of group {name} did not end")
            stop = True
            return
        rc, text, t0, t1 = res['rc'], res['text'], i['t0'], res['t1']
        dt = round(t1 - t0, 1)
        gw = round(min(t1 - t0, slot_wait_s(i['events'], t1)), 1)
        ge = round(max(0.0, dt - gw), 1)
        ld, mm = _load_mem_snapshot()
        rec = {'name': name, 'cmd': i['cmd'], 'exit_code': rc, 'status': 'pass' if rc == 0 else 'fail',
               'duration_s': dt, 'wait_s': gw, 'exec_s': ge, 'load': ld}
        if i['others']:
            rec['parallel_with'] = i['others']
        st['groups'].append(rec)
        suiteprogress.end(suite, suiteprogress.PASSED if rc == 0 else suiteprogress.FAILED, t1)
        print(f"--- [{name}] exit={rc} duration={dt}s wait={gw}s exec={ge}s "
              f"load={ld} | {mm} ---", file=log_fp, flush=True)
        if rc == 0:
            return
        stop = stop or not keep_going
        host = suiteprogress.ERROR  # #799: a failure that is the host's, not the PR's
        if name == 'vitest' and vitest_rpc_timeout_only(text):
            suiteprogress.end(suite, host, t1)
            first_exc = first_exc or HostError(
                f"vitest exited {rc} with every test passed and only "
                'the vitest worker RPC timeout (Timeout calling "onTaskUpdate")')
            return
        pg_error = postgres_setup_error(text) if (
            rc == testpg.SETUP_EXIT and postgres_group(st.get('repo') or '', name)) else None
        if pg_error:  # tangentswarm #838: the throwaway server failed, not a test
            suiteprogress.end(suite, host, t1)
            first_exc = first_exc or HostError(f'{name}: the test Postgres server failed: {pg_error}')
            return
        stale = leftover_session(text, t0, i['cleared'])
        if stale is not None:
            suiteprogress.end(suite, host, t1)
            first_exc = first_exc or HostError(f"{name} exited {rc} on mna session pid {stale}, "
                                               "left running by an earlier run")
            return
        gap = setup_gap(text, wt, env_base.get('MN_TEST_PY'))
        if gap:  # tangentswarm #712: the runner venv lacks a test package
            suiteprogress.end(suite, host, t1)
            first_exc = first_exc or SetupError(
                f"the test venv has no module {', '.join(gap)} (group {name} exited {rc}); add it to "
                "[staging_tests] python_requirements")
            return
        if failed_group is None:
            failed_group, error = name, f'{name} exited {rc}'

    def stop_progress(name=None):
        for n in ([name] if name else list(progress)):
            pr_ = progress.pop(n, None)
            if pr_ is not None:
                pr_.__exit__(None, None, None)  # outside the lock: it joins a thread that takes it

    try:
        with lock:
            fill()
        while running:
            res = done.get()
            stop_progress(res['name'])
            with lock:
                finish(res)
                show()
                fill()
    except BaseException:
        stop_groups(threads, cancel)
        raise
    finally:
        stop_progress()
    return failed_group, error, first_exc


GROUP_STOP_S = 60.0  # how long stop_groups waits for the group threads


def stop_groups(threads, cancel: threading.Event, limit: float | None = None, end=None) -> list:
    """Codex on PR #805: the runner is stopped (an interrupt, an error) while group threads run.
    Tell them to start no more commands, then end their processes by tag until each thread is
    done: a thread that passed its cancel check just before the cancel starts a command that
    carries its tag, so the next round ends it. Only after that may the runner give back its
    priority hold and runner.lock. Returns the threads still alive at the limit."""
    cancel.set()
    end = end or end_run
    limit = GROUP_STOP_S if limit is None else limit
    deadline = time.monotonic() + limit
    alive = [(th, tag) for th, tag in threads if th.is_alive()]
    while alive and time.monotonic() < deadline:
        for _th, tag in alive:
            end(tag)
        for th, _tag in alive:
            th.join(timeout=0.2)
        alive = [(th, tag) for th, tag in alive if th.is_alive()]
    return [th for th, _tag in alive]



def run_once(repo: str, pr: int, head: str, branch: str = '',
             log_path: str | None = None, state_dir: Path | None = None, job: str = '') -> int:
    """One run in this process. job (tangentswarm #839): a scheduled run of main: its groups come
    from scheduledci, a failed group does not stop the others, and no cascade is woken."""
    d = repo_dir(repo, state_dir)
    d.mkdir(parents=True, exist_ok=True)
    lp = Path(log_path) if log_path else d / f"{head[:8]}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}.log"
    # One runner at a time on this host, for every repo: the tests must not starve the swarm.
    # A scheduled run (#839) has its own state_dir, but the same worktree, cargo target and mna
    # test homes as the Merging runs: it takes their lock.
    lock_path = (STATE_DIR if job else state_dir or STATE_DIR) / 'runner.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # tangentswarm #737: the test-slot calls of this run (npm ci, pip, the groups) append their
    # wait and acquire times here; one file per run, so an older run of the head counts nothing.
    events = lp.with_name(lp.stem + '.slot.jsonl')
    events.write_text('')
    t0_all = time.time()
    load_before, mem_before = _load_mem_snapshot()
    run_tag = uuid.uuid4().hex  # #763: every process of this run's groups carries it
    with _state_lock(repo, state_dir):
        st = read_state(repo, head, state_dir) or {}
        if st.get('status') == CANCELED:  # tangentswarm #781: canceled before this runner wrote
            print(f"localtests: the run of {repo} {head[:8]} was canceled before it began", file=sys.stderr)
            return 1
        st.update({
            'repo': repo, 'pr': int(pr), 'head': head, 'branch': branch or '',
            'status': 'running', 'pid': os.getpid(),
            'started': st.get('started') or int(t0_all),
            'groups': [], 'suites': [], 'current_group': 'waiting for runner lock', 'log': str(lp),
            'load_before': load_before, 'mem_before': mem_before,
            'exec_clock': 1, 'slot_events': str(events), 'run_tag': run_tag,
        })
        # #803: the group tags, wait files and running groups of an earlier run of the head are
        # not this run's: an old wait file would count in this run's clocks.
        for k in ('exec_started_at', 'lock_wait_s', 'wait_s', 'exec_s', 'group_tags', 'group_events',
                  'group_ends', 'running_groups'):
            st.pop(k, None)
        write_state(repo, head, st, state_dir)

    st_lock = threading.RLock()  # #803: the group threads and Progress threads share st

    def save():
        # tangentswarm #781: never write over a canceled run (cancel) or the record of a newer
        # run of the head: the record is this run's only while it carries this run's tag.
        with st_lock, _state_lock(repo, state_dir):
            cur = read_state(repo, head, state_dir)
            if cur and (cur.get('status') == CANCELED or cur.get('run_tag') != run_tag):
                return
            write_state(repo, head, st, state_dir)

    holds = contextlib.ExitStack()  # the Merging priority hold of the group loop (#738)
    running: dict = {}  # #803: the groups that run now, name -> their run tag
    # The prepare steps (npm ci, pip) call test-slot with os.environ, the groups with env_base.
    with _env(SLOT_STATE_ENV, str(events)), open(lock_path, 'w') as lf, open(lp, 'a') as log_fp:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            got = time.time()
            st['exec_started_at'] = round(got, 3)
            st['lock_wait_s'] = round(max(0.0, got - float(st['started'])), 1)
            print(f"=== localtests start: {repo}#{pr} {head[:8]} ({branch}) ===", file=log_fp, flush=True)
            print(f"load_before={load_before} | {mem_before}", file=log_fp, flush=True)
            print(f"runner.lock wait={st['lock_wait_s']}s", file=log_fp, flush=True)
            st['current_group'] = 'preparing worktree'
            save()
            MERGED_MAIN.pop(str(worktree(repo)), None)
            wt = _prepare_worktree(repo, head, branch, log_fp)
            st['main'] = MERGED_MAIN.pop(str(wt), None)  # tangentswarm #795: the merged tree
            save()

            env_base = dict(os.environ)
            env_base['CARGO_TARGET_DIR'] = str(checkout(repo) / 'tools/mna/target')
            env_base['CARGO_BUILD_JOBS'] = '2'
            env_base[RUN_TAG] = run_tag
            venv_py = wt / '.venv/bin/python'
            if venv_py.exists():
                env_base['MN_TEST_PY'] = str(venv_py)

            mod = _load_affected_tests(wt)
            dropped = {}
            if job:
                from . import scheduledci
                paths, notes, skipped = [], [], []
                groups = scheduledci.groups(job, repo, mod, wt, log_fp)
                # test-slot's own limit for one job must not be shorter than the run's
                env_base['TEST_SLOT_MAX_SECONDS'] = str(limit_s(st))
            else:
                paths = mod.changed('origin/main', wt)
                groups, notes = mod.plan(paths, wt)
                groups, skipped = pick_groups(repo, add_postgres_groups(repo, groups))
                groups, more, dropped = unit_groups(repo, groups, mod, wt, paths)
                notes = [*notes, *more]
            st['changed_paths'] = len(paths)
            st['notes'] = list(notes)
            # #799: every suite of the repo, with the selected ones queued, saved with the plan
            configured = suites(repo) if not job else None
            if job:
                order = [g.name for g in groups]
            else:
                order = [*configured, *skipped] if configured is not None else all_suites(mod)
            st['suites'] = suiteprogress.plan(order, [g.name for g in groups], configured, dropped)
            save()
            print(f"changed_paths={len(paths)} selected={[g.name for g in groups]}", file=log_fp, flush=True)
            if skipped:
                print(f"  skipped groups not in [staging_tests] suites: {skipped}", file=log_fp, flush=True)
            for note in notes:
                print(f"  note: {note}", file=log_fp, flush=True)

            _use_unlocked(wt, groups, log_fp)

            slot = [str(TEST_SLOT)] if TEST_SLOT.exists() else []
            workers = vitest_workers()
            limit = parallel_groups()
            floor = parallel_mem_floor()
            if slot:
                # tangentswarm #738: one Merging priority hold across every group of this pass, so
                # no worker job takes the slot between two groups. Each group runs with Merging
                # priority and names the hold, so test-slot counts the hold as covered while a
                # group holds the slot. The finally below releases the hold on every path.
                # #803: the hold wants a slot for each group that may run at once.
                hold = holds.enter_context(testslot.priority_hold(
                    cmd=f'localtests {repo}#{pr} {head[:8]}', want=min(limit, max(1, len(groups)))))
                env_base = slot_env(env_base, hold)
            failed_group, error, first_exc = _run_groups(
                groups, st, save, log_fp, lp, wt, env_base, slot, run_tag, workers, limit, floor,
                running, st_lock, keep_going=bool(job))
            if first_exc is not None:
                raise first_exc
            st['failed_group'] = failed_group
            st['error'] = error
            st['status'] = 'fail' if failed_group else 'pass'
        except SetupError as e:  # tangentswarm #712, #755: the host's fault, not the PR's
            st['error'] = f"runner {'host' if isinstance(e, HostError) else 'setup'} error: {e}"
            st['status'] = 'error'
            _suite_error(st)
        except Exception as e:
            st['error'] = f'{type(e).__name__}: {e}'
            st['status'] = 'fail'
            _suite_error(st)
        finally:
            for tag in list(running.values()):  # #803: interrupted while groups ran: end them
                end_run(tag)
            holds.close()
            load_after, mem_after = _load_mem_snapshot()
            st['current_group'] = None
            st['running_groups'] = []
            st['finished'] = int(time.time())
            t_end = time.time()
            st['duration_s'] = round(t_end - t0_all, 1)
            wait, exec_ = clocks(st, t_end)
            st['wait_s'], st['exec_s'] = round(wait, 1), round(exec_, 1)
            st['load_after'] = load_after
            st['mem_after'] = mem_after
            if st.get('status') == 'running':  # interrupted: never leave 'running' behind (#752: 'error')
                st['status'] = 'error'
                st['error'] = st.get('error') or 'local test runner was interrupted'
            # #799: no suite stays 'running' or 'queued' in an ended run
            suiteprogress.close(st.get('suites'), suiteprogress.ERROR, t_end)
            save()
            _append_tsv(st, d)
            print(f"\n=== localtests {st['status']}: {st.get('error') or summary(st)} "
                  f"| wait={st['wait_s']}s exec={st['exec_s']}s "
                  f"| load_after={load_after} | {mem_after} ===", file=log_fp, flush=True)
            fcntl.flock(lf, fcntl.LOCK_UN)

    if not job:
        _wake_cascade(repo, pr, st['status'])
    return 0 if st['status'] == 'pass' else 1


# ---------------------------------------------------------------- CLI

def _known_repos() -> list[str]:
    repos = []
    try:
        from . import board
        repos += list(board.all_repos())
    except Exception:
        pass
    v = config.get('staging_tests', 'mode', default=None)
    if isinstance(v, dict):
        repos += list(v)
    repos += list(load_overrides())
    return list(dict.fromkeys(repos))


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['run']:  # the detached runner (start() spawns it)
        ap = argparse.ArgumentParser(prog='tangentswarm.localtests run')
        ap.add_argument('--repo', required=True)
        ap.add_argument('--pr', type=int, required=True)
        ap.add_argument('--head', required=True)
        ap.add_argument('--branch', default='')
        ap.add_argument('--log', default='')
        ap.add_argument('--state-dir', default='')
        ap.add_argument('--job', default='')
        a = ap.parse_args(argv[1:])
        return run_once(a.repo, a.pr, a.head, a.branch, a.log or None,
                        Path(a.state_dir) if a.state_dir else None, a.job)
    ap = argparse.ArgumentParser(prog='swarm-staging-tests', description=__doc__.split('\n')[0])
    ap.add_argument('repo', nargs='?', help='owner/repo')
    ap.add_argument('action', nargs='?', choices=(*MODES, 'config', 'status'),
                    help='local|github: set the override; config: clear it; status: show one head')
    ap.add_argument('--head', default='', help='with status: the commit sha')
    a = ap.parse_args(argv)
    if a.action and not a.repo:
        ap.error('give a repo')
    try:
        if a.action in MODES:
            set_override(a.repo, a.action)
        elif a.action == 'config':
            set_override(a.repo, None)
        elif a.action == 'status':
            if not a.head:
                ap.error('status needs --head')
            kind, st = verdict(a.repo, a.head)
            print(json.dumps({'mode': mode(a.repo), 'verdict': kind, 'state': st}, indent=2))
            return 0
    except ValueError as e:
        print(f'swarm-staging-tests: {e}', file=sys.stderr)
        return 2
    for repo in ([a.repo] if a.repo else _known_repos()):
        m, why = mode_why(repo)
        print(f'{repo}: {m} ({why})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
