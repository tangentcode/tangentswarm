"""Park idle platform Claudes under memory pressure, and resume them with one command.

bin/swarm-park-slice and bin/swarm-resume are thin wrappers around park_main() and
resume_main() (until #214 they were ~/bin/swarm-park and ~/bin/swarm-resume; the package's
swarm-park console script is tangentswarm.parking, a different tool). Every host action goes through Host, so tests/test_swarm_parking.py can swap
in a fake. tangentswarm #214: this module lived untracked in ~/bin until it moved here.
Claudes are only ever typed to through tangentswarm.agents.tell_agent with
require_empty_prompt=True. The one raw tmux send-keys is the launch line typed into a
bash shell that was just checked to be idle at an empty prompt in the worker's worktree.

Every agents window is a persistent bash shell in its worktree (Michal's rule). Window
names are <repo-code>-<PR>-<branch> (platform is always mn; / in the branch becomes -),
and new windows are inserted in sorted order. A
resume creates the shell (tmux new-window ... -c WORKTREE bash) or reuses the window's
idle shell, then types the scoped launch line into it (send-keys -l, then a separate
Enter). When Claude exits, the shell and directory survive with the launch line in
history, so up-arrow resumes. Parking only /exits Claude; nothing here kills a window.

Locks (all under ~/var/swarm-locks, flock):
  registry.lock      held only around one read-modify-write of ~/var/swarm-parked.tsv
  park.lock          one parker at a time (cron, manual, or a resume asking for room)
  resume-<window>    one resume per window; a parker skips a window whose resume
                     lock is held, and never waits on it
A resume holds only its window lock while it runs swarm-park, so the two never deadlock.
"""
import argparse
import contextlib
import datetime
import fcntl
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

from . import gitahead, localcfg, resume_resolve, resumedialog

HOME = Path.home()
VAR = Path(os.environ.get('SWARM_PARK_VAR', HOME / 'var'))
REGISTRY = VAR / 'swarm-parked.tsv'
LOCKS = VAR / 'swarm-locks'
SESSION = 'agents'
SLICE = 'swarm-workers.slice'
NO_LIMIT = 1 << 62  # bytes: the MemoryHigh of a slice that has none
RUNTIME_DIR = f'/run/user/{os.getuid()}'
PLATFORM = localcfg.MAIN_CLONE
CLAUDE = HOME / '.npm-global' / 'bin' / 'claude'
SLOT_DIR = HOME / '.cache' / 'test-slot'
RESERVED = set(localcfg.words('parking', 'reserved_windows'))  # windows that are never parked
FIELDS = ['window', 'pane', 'session', 'worktree', 'branch', 'pr', 'head', 'parked_at']
MB = 1024 ** 2
PRESSURE_FLOOR_MB = 700
RESUME_PARK_NEED_MB = 450
RESUME_MIN_MB = 400
MESSAGE_MAX = 4000
SHELL = ('/bin/bash', '-l')
SHELL_NAMES = {'bash'}
SHELL_WAIT = 15.0
ENTER_DELAY = 0.5

# Repo codes are per git repository, not per product: [window_codes] "owner/repo" = "code". They
# win over the window_code of the repo's board, and name the repos that are on no board.
REPO_CODES = {k: str(v) for k, v in localcfg.table('window_codes').items()}
# directory name -> code. A name that two owners have with different codes is not here: the origin
# URL of the worktree decides then (code_for_path).
PATH_STEM_CODES = {k.split('/')[-1]: v for k, v in REPO_CODES.items()
                   if not any(o.split('/')[-1] == k.split('/')[-1] and c != v for o, c in REPO_CODES.items())}
WINDOW_NAME_RE = re.compile(r'^([a-z][a-z0-9]*)-(\d+)-(.+)$')
VN_RE = re.compile(r'^(.*)-v(\d+)$')


def github_repo(url):
    """owner/name from a git remote URL, or None."""
    if not url:
        return None
    url = url.strip().removesuffix('.git')
    for prefix in ('https://github.com/', 'git@github.com:', 'ssh://git@github.com/'):
        if url.startswith(prefix):
            return url[len(prefix):]
    m = re.search(r'github\.com[:/]([^/]+/[^/]+)$', url)
    return m.group(1) if m else None


def repo_code(repo):
    """Short window code for owner/name, or a compact fallback from the repo name."""
    if not repo:
        return None
    if repo in REPO_CODES:
        return REPO_CODES[repo]
    from . import board
    code = board.window_code(repo)  # tangentswarm #594: the launch's own code for a board repo
    if code:
        return code
    name = re.sub(r'[^a-z0-9]+', '', repo.split('/', 1)[-1].lower())
    return name[:8] or None


def branch_slug(branch):
    return (branch or '').replace('/', '-')


def parse_window_name(name):
    """(code, pr, rest) if name is code-PR-branch, else None. rest may end in -shell."""
    m = WINDOW_NAME_RE.match(name or '')
    return (m.group(1), int(m.group(2)), m.group(3)) if m else None


def window_branch_slug(name):
    """Branch slug encoded in a window name, without a trailing -shell disambiguator."""
    parsed = parse_window_name(name)
    if not parsed:
        return name or ''
    rest = parsed[2]
    return rest[:-6] if rest.endswith('-shell') else rest


def code_for_path(path, host=None):
    """Window code for a worktree path, from the path stem or the origin URL."""
    from . import board
    stem = board.checkout_name(Path(path).name) if path else ''  # tangentswarm #594: minavo.app.<slug>
    if stem in PATH_STEM_CODES:
        return PATH_STEM_CODES[stem]
    if host is not None and path:
        r = host.git(path, 'remote', 'get-url', 'origin')
        if r.returncode == 0:
            code = repo_code(github_repo(r.stdout))
            if code:
                return code
    return None


def canonical_window_name(path, branch, pr, host=None):
    """code-PR-branch, or the branch slug when there is no PR number yet."""
    from . import board
    slug = branch_slug(branch)
    if not pr:
        return slug
    code = code_for_path(path, host) or board.window_code(localcfg.MAIN_REPO)
    return f'{code}-{int(pr)}-{slug}'


def base_branch(branch):
    m = VN_RE.match(branch or '')
    return m.group(1) if m else branch


def pr_of_worktree(host, window, wt, branch):
    """The PR a parked worker belongs to, for its registry row (tangentswarm #214).

    1. The PR in the window name code-PR-branch: the swarm named the window for the PR it
       assigned, and a -vN copy branch keeps it. The code must be the worktree's repo code
       or a legacy product prefix (avo, ptw, ...). Another repo's code (swarm-12-x on a
       platform worktree) names another repo's PR, so it is not used.
    2. Else gh, in the worktree's own GitHub repo (its origin), for the checked-out branch,
       then the base of a -vN branch. The repo comes from the worktree, never a fixed one.
    '' when neither gives one."""
    parsed = parse_window_name(window)
    repo_codes = set(REPO_CODES.values()) | set(PATH_STEM_CODES.values())
    if parsed and (parsed[0] == code_for_path(wt, host) or parsed[0] not in repo_codes):
        return str(parsed[1])
    r = host.git(wt, 'remote', 'get-url', 'origin')
    gh = github_repo(r.stdout) if r.returncode == 0 else None
    return resume_resolve.pr_for_naming(host, sys.modules[__name__], gh, branch) if gh else ''


def window_sort_key(name):
    """Unpatterned names first (lexicographic), then code, numeric PR, full name."""
    parsed = parse_window_name(name)
    if not parsed:
        return (0, name or '', 0, name or '')
    code, pr, _rest = parsed
    return (1, code, pr, name or '')


def pick_live_window(panes, *, key=None, pr=None, branch=None, wt=None):
    """Best matching agents window from pane dicts, or None.

    Prefer a canonical code-PR-branch name over a -shell duplicate, then the
    lexicographically earlier name. Matching is by exact name, PR number, branch
    slug, or worktree path, so old product prefixes and unnumbered names still hit.
    """
    slug = branch_slug(branch) if branch else None
    parsed_key = parse_window_name(key) if key else None
    key_slug = window_branch_slug(key) if key else None
    if parsed_key and pr is None:
        pr = parsed_key[1]
    pr_n = int(pr) if pr not in (None, '') else None
    wt_real = os.path.realpath(wt) if wt else None
    seen, matches = set(), []
    for p in panes:
        if p.get('session') != SESSION:
            continue
        name = p.get('window') or ''
        if name in seen:
            continue
        seen.add(name)
        parsed = parse_window_name(name)
        path = p.get('path') or ''
        hit = False
        if key and name == key:
            hit = True
        if pr_n is not None and parsed and parsed[1] == pr_n:
            hit = True
        if slug and name in (slug, branch, 'claude-' + slug):
            hit = True
        if key_slug and (name == key_slug or (parsed and window_branch_slug(name) == key_slug)):
            hit = True
        if wt_real and path and os.path.realpath(path) == wt_real:
            hit = True
        if hit:
            matches.append(p)
    if not matches:
        return None

    def rank(p):
        name = p.get('window') or ''
        parsed = parse_window_name(name)
        canonical = 0 if parsed and not name.endswith('-shell') else 1
        return (canonical, name)

    matches.sort(key=rank)
    return matches[0]


def session_client_panes(host, session=SESSION):
    """(client tty, pane id) for each client attached to session."""
    r = host.run('tmux', 'list-clients', '-t', session, '-F', '#{client_tty}\t#{pane_id}', check=False)
    out = []
    if r.returncode:
        return out
    for line in r.stdout.splitlines():
        tty, sep, pane = line.partition('\t')
        if sep and tty and pane:
            out.append((tty, pane))
    return out


def _log_stderr(msg):
    print(msg, file=sys.stderr)


def restore_client_panes(host, clients, log=_log_stderr):
    """Put each client back on the pane it was viewing. Returns the number of clients restored.

    The target of switch-client is the pane id alone: a pane id is unique on the tmux server, and
    '<client tty>:<pane id>' is not a tmux target (#518). A failed restore is logged, never hidden,
    and it does not stop the restore of the other clients."""
    done = 0
    for tty, pane in clients:
        try:
            r = host.run('tmux', 'switch-client', '-c', tty, '-t', pane, check=False)
        except Exception as e:
            log(f'sort windows: could not put client {tty} back on pane {pane}: {e}')
            continue
        if r.returncode:
            why = (getattr(r, 'stderr', '') or '').strip() or f'exit {r.returncode}'
            log(f'sort windows: could not put client {tty} back on pane {pane}: {why}')
            continue
        done += 1
    return done


def sort_session_windows(host, session=SESSION, log=_log_stderr):
    """Reorder session windows in window_sort_key order. The sort runs also while a client is
    attached: each attached client is put back on the pane it was viewing."""
    clients = session_client_panes(host, session)
    try:
        _sort_session_windows(host, session)
    finally:
        restore_client_panes(host, clients, log=log)


def _sort_session_windows(host, session):
    r = host.run('tmux', 'list-windows', '-t', session, '-F', '#{window_index} #{window_name}')
    rows = []
    for line in r.stdout.splitlines():
        idx_s, sep, name = line.partition(' ')
        if not sep or not idx_s.isdigit():
            continue
        rows.append((int(idx_s), name))
    if not rows:
        return
    desired = [name for _idx, name in sorted(rows, key=lambda row: window_sort_key(row[1]))]
    # Compact to 0..n-1 first so swap targets exist, without changing the current window.
    host.run('tmux', 'move-window', '-r', '-d', '-t', session, check=False)
    r2 = host.run('tmux', 'list-windows', '-t', session, '-F', '#{window_index} #{window_name}')
    current = {}
    for line in r2.stdout.splitlines():
        idx_s, sep, name = line.partition(' ')
        if sep and idx_s.isdigit():
            current[name] = int(idx_s)
    if [name for name, _idx in sorted(current.items(), key=lambda kv: kv[1])] == desired:
        return
    for i, name in enumerate(desired):
        cur = current.get(name)
        if cur is None or cur == i:
            continue
        occupant = next((n for n, idx in current.items() if idx == i), None)
        host.run('tmux', 'swap-window', '-d', '-s', f'{session}:{cur}', '-t', f'{session}:{i}')
        current[name] = i
        if occupant is not None:
            current[occupant] = cur




class Refused(Exception):
    """A safety check failed; nothing was changed."""


def et_now():
    return datetime.datetime.now(ZoneInfo('America/New_York')).isoformat(timespec='seconds')


# ---------------------------------------------------------------------------
# locks and the registry

@contextlib.contextmanager
def flocked(name, blocking=True, timeout=None):
    """Hold ~/var/swarm-locks/<name>. Non-blocking: yield False if someone else holds it."""
    LOCKS.mkdir(parents=True, exist_ok=True)
    f = open(LOCKS / name, 'a')
    try:
        got = False
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except BlockingIOError:
                if not blocking or (deadline is not None and time.monotonic() >= deadline):
                    break
                time.sleep(0.2)
        yield got
    finally:
        f.close()


def lock_held(name):
    with flocked(name, blocking=False) as got:
        return not got


def resume_lock(window):
    return 'resume-' + re.sub(r'[^A-Za-z0-9_.-]', '_', window)


def read_registry():
    if not REGISTRY.exists():
        return []
    rows = []
    for line in REGISTRY.read_text().splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        parts = line.split('\t')
        rows.append(dict(zip(FIELDS, parts + [''] * (len(FIELDS) - len(parts)))))
    return rows


def _write_registry(rows):
    VAR.mkdir(parents=True, exist_ok=True)
    tmp = REGISTRY.with_name(f'.{REGISTRY.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}')
    with open(tmp, 'w') as f:
        f.write('#' + '\t'.join(FIELDS) + '\n')
        for r in rows:
            f.write('\t'.join(str(r.get(k, '')).replace('\t', ' ').replace('\n', ' ') for k in FIELDS) + '\n')
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, REGISTRY)


def update_registry(fn):
    """Apply fn(rows) -> rows under the registry lock and write atomically. Returns the old rows."""
    with flocked('registry.lock'):
        old = read_registry()
        _write_registry(fn([dict(r) for r in old]))
        return old


def upsert(entry):
    return update_registry(lambda rows: [r for r in rows if r['window'] != entry['window']] + [entry])


def remove_window(window):
    update_registry(lambda rows: [r for r in rows if r['window'] != window])


def restore_window(window, old_rows):
    """Put back exactly what the registry held for window before a failed park."""
    prior = [r for r in old_rows if r['window'] == window]
    update_registry(lambda rows: [r for r in rows if r['window'] != window] + prior)


# ---------------------------------------------------------------------------
# the host

class Host:
    """Real tmux, git, systemd, /proc and tangentswarm."""

    def __init__(self):
        from . import agents, registry, tmux
        self.agents, self.tmux, self.registry = agents, tmux, registry
        self.tmux_run = tmux.run_checked
        self.env = dict(os.environ, XDG_RUNTIME_DIR=RUNTIME_DIR)

    def run(self, *argv, cwd=None, check=True):
        from . import gqlmeter
        r = gqlmeter.run(argv, cwd=cwd, env=self.env, capture_output=True, text=True)  # tangentswarm #903
        if check and r.returncode:
            raise RuntimeError(f"{shlex.join(argv)}: {r.stderr.strip() or r.returncode}")
        return r

    def panes(self):
        fmt = '\t'.join(['#{session_name}', '#{window_index}', '#{window_name}', '#{pane_id}',
                         '#{pane_pid}', '#{pane_dead}', '#{window_activity}', '#{pane_current_path}',
                         '#{window_panes}'])
        r = self.run('tmux', 'list-panes', '-s', '-t', SESSION, '-F', fmt, check=False)
        if r.returncode:
            raise Refused(f"cannot list tmux session {SESSION!r}: {r.stderr.strip()}")
        out = []
        for line in r.stdout.splitlines():
            s, wi, wn, pid_, ppid, dead, act, path, n = line.split('\t')
            out.append(dict(session=s, window_index=wi, window=wn, pane=pid_, pid=int(ppid),
                            dead=dead not in ('', '0'), activity=int(act or 0), path=path, panes=int(n)))
        return out

    def agent(self, pane):
        info = self.agents.pane_agent(pane)
        return info.get('agent'), info.get('agent_pid')

    def screen(self, pane):
        raw = self.tmux.capture_pane(pane, escapes=True)
        return self.agents.strip_ansi(raw), self.agents.claude_prompt_blank(self.agents.input_view(raw))

    def git(self, wt, *args):
        return self.run('git', '-C', str(wt), *args, check=False)

    def memory(self):
        """(MemoryHigh, the slice's memory in use). The use is MemoryCurrent less the reclaimable
        file cache and slab of its memory.stat (launches.in_use; tangentswarm #550: MemoryCurrent
        alone made the headroom look short, so idle Claudes were parked and resumes were held).
        A slice that does not run uses 0 bytes (launches.slice_down, tangentswarm #1013); with no
        unit file it has no MemoryHigh either, and the headroom is NO_LIMIT."""
        from . import launches
        r = self.run('systemctl', '--user', 'show', SLICE, '-p', 'MemoryCurrent', '-p', 'MemoryHigh',
                     '-p', 'ControlGroup', '-p', 'ActiveState', check=False)
        vals = dict(l.split('=', 1) for l in r.stdout.splitlines() if '=' in l)
        try:
            if launches.slice_down(vals):
                high = vals['MemoryHigh'].strip()
                return (NO_LIMIT if high == 'infinity' else int(high)), 0
            high, cur = int(vals['MemoryHigh']), int(vals['MemoryCurrent'])
        except (KeyError, ValueError):
            raise Refused(f"cannot read {SLICE} MemoryHigh/MemoryCurrent: {r.stdout.strip() or r.stderr.strip()}")
        return high, launches.in_use(cur, self.memory_stat(vals.get('ControlGroup', '').strip()))

    def memory_stat(self, cgroup):
        from . import launches
        return launches._memory_stat(cgroup)

    def cgroup(self, pid):
        try:
            return Path(f'/proc/{pid}/cgroup').read_text().strip().split('::', 1)[-1]
        except OSError:
            return None

    def processes(self):
        """[(pid, cgroup, cwd or None, ancestor pids)] of our processes. Reads only what any of our
        processes exposes (cgroup, stat); a cwd we may not read is None."""
        me, out = os.getuid(), []
        for d in Path('/proc').iterdir():
            if not d.name.isdigit() or int(d.name) == os.getpid():
                continue
            try:
                if d.stat().st_uid != me:
                    continue
                cg = (d / 'cgroup').read_text().strip().split('::', 1)[-1]
            except OSError:
                continue
            try:
                cwd = os.readlink(d / 'cwd')
            except OSError:
                cwd = None
            out.append((int(d.name), cg, cwd, self.ancestors(int(d.name))))
        return out

    def uses_slot(self, pid):
        """True if pid runs test-slot, holds or waits for a slot lease, or has a slot lock open.
        Raises Refused if pid cannot be inspected."""
        keys, paths = set(), set()
        for f in SLOT_DIR.glob('slot-*.lock') if SLOT_DIR.exists() else []:
            st = f.stat()
            keys.add(f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}")
            paths.add(str(f))
        for line in Path('/proc/locks').read_text().splitlines():
            parts = line.replace('->', ' ').split()
            if len(parts) >= 6 and parts[5] in keys and parts[4] == str(pid):
                return True
        try:
            if b'test-slot' in Path(f'/proc/{pid}/cmdline').read_bytes():
                return True
            for fd in Path(f'/proc/{pid}/fd').iterdir():
                try:
                    if os.readlink(fd) in paths:
                        return True
                except FileNotFoundError:
                    continue
        except FileNotFoundError:
            return False
        except PermissionError as e:
            raise Refused(f"cannot inspect process {pid} for test-slot use: {e}")
        return False

    def ancestors(self, pid):
        out = []
        while pid > 1 and len(out) < 64:
            try:
                stat = Path(f'/proc/{pid}/stat').read_text()
                pid = int(stat.rsplit(')', 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                break
            out.append(pid)
        return out

    def pid_alive(self, pid):
        """True while pid runs; a zombie (state Z) or a vanished pid has exited."""
        try:
            stat = Path(f'/proc/{pid}/stat').read_text()
        except OSError:
            return False
        return stat.rsplit(')', 1)[1].split()[0] not in ('Z', 'X')

    def pane_alive(self, pane):
        """True only if tmux lists exactly this pane id and it is not dead. display-message on a
        closed pane can exit 0 with blank fields, so membership comes from list-panes -a."""
        r = self.run('tmux', 'list-panes', '-a', '-F', '#{pane_id}\t#{pane_dead}', check=False)
        if r.returncode:
            raise Refused(f"cannot list tmux panes: {r.stderr.strip()}")
        for line in r.stdout.splitlines():
            pid_, _, dead = line.partition('\t')
            if pid_ == pane:
                return dead.strip() in ('', '0')
        return False

    def send_key(self, pane, key):
        """One tmux key (a menu digit or Enter) to pane."""
        self.run('tmux', 'send-keys', '-t', pane, key)

    def tell(self, pane, text):
        self.agents.tell_agent(pane, text, require_empty_prompt=True)

    def clear_agent_input(self, pane):
        """tangentswarm #828: clear the unsent text in the input box of pane's Claude
        (TuiAgent.clear_leftover). True when the prompt reads blank after."""
        return self.agents.ClaudeTui(pane).clear_leftover()

    def new_shell(self, window, cwd):
        """A new agents window running an interactive bash in cwd. Returns its pane id."""
        r = self.run('tmux', 'new-window', '-d', '-P', '-F', '#{pane_id}', '-t', SESSION + ':',
                     '-n', window, '-c', str(cwd), '--', *SHELL)
        pane = r.stdout.strip()
        try:
            sort_session_windows(self)
        except Exception:
            pass
        return pane

    def shell_state(self, pane):
        """(foreground command, current path, cursor line) of pane, or None if it is gone."""
        r = self.run('tmux', 'display-message', '-p', '-t', pane,
                     '#{pane_id}\t#{pane_current_command}\t#{pane_current_path}\t#{cursor_y}', check=False)
        parts = r.stdout.rstrip('\n').split('\t')
        if r.returncode or len(parts) != 4 or parts[0] != pane:
            return None
        lines = self.run('tmux', 'capture-pane', '-p', '-t', pane, check=False).stdout.split('\n')
        y = int(parts[3]) if parts[3].isdigit() else -1
        return parts[1], parts[2], lines[y] if 0 <= y < len(lines) else ''

    def shell_problem(self, pane, wt, first=False):
        """tangentswarm.registry's positive empty-input check (first=True for a shell we just
        created: it records that shell's prompt as the only one accepted later)."""
        check = self.registry.first_prompt_problem if first else self.registry.shell_problem
        return check(pane, str(wt), self.tmux_run)

    def type_line(self, pane, line):
        """Type line, then press Enter only if it reads back exactly after the known prompt."""
        try:
            self.registry.type_launch_line(pane, line, self.tmux_run)
        except (self.registry.AgentError, self.tmux.TmuxError) as e:
            raise Refused(f"{pane}: {e}")

    def run_park(self, need_mb):
        """park_main --if-pressure in a child process (it takes park.lock; the resume holds only
        its window lock). This checkout's module, not a swarm-park found on PATH: the package's
        swarm-park console script is tangentswarm.parking, with other arguments."""
        src = str(Path(__file__).resolve().parent.parent)
        env = dict(self.env, PYTHONPATH=os.pathsep.join(filter(None, [src, self.env.get('PYTHONPATH')])))
        return subprocess.run([sys.executable, '-m', 'tangentswarm.swarm_parking', 'park',
                               '--if-pressure', '--need', str(need_mb)], env=env).returncode

    def sleep(self, s):
        time.sleep(s)

    def now(self):
        return time.time()


# ---------------------------------------------------------------------------
# parking

IDLE_SETTLE = 2.0
EXIT_WAIT = 30.0


def is_platform_worktree(host, path):
    r = host.git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir', '--show-toplevel')
    if r.returncode:
        return None
    common, top = r.stdout.split('\n')[:2]
    return top if Path(common) == PLATFORM / '.git' else None


def headroom(host):
    high, cur = host.memory()
    return high - cur


def in_slice(cgroup):
    return bool(cgroup) and f'/{SLICE}/' in cgroup


def check_worker(host, p, procs=None):
    """Return the facts needed to park pane p, or raise Refused with the reason."""
    w = p['window']
    if w in RESERVED:
        raise Refused(f"{w}: reserved, never parked")
    if p['panes'] != 1:
        raise Refused(f"{w}: {p['panes']} panes in the window; cannot tell which is the worker")
    if p['dead']:
        raise Refused(f"{w}: pane {p['pane']} is dead")
    if lock_held(resume_lock(w)):
        raise Refused(f"{w}: a resume of this window is in progress")
    wt = is_platform_worktree(host, p['path'])
    if not wt:
        raise Refused(f"{w}: {p['path']} is not a platform worktree")
    agent, apid = host.agent(p['pane'])
    if agent != 'claude' or not apid:
        raise Refused(f"{w}: pane {p['pane']} is not running Claude in the foreground ({agent or 'none'})")
    screen, blank = host.screen(p['pane'])
    if 'esc to interrupt' in screen:
        raise Refused(f"{w}: busy (shows 'esc to interrupt')")
    if not blank:
        raise Refused(f"{w}: prompt is not empty")
    host.sleep(IDLE_SETTLE)
    screen2, blank2 = host.screen(p['pane'])
    if screen2 != screen or not blank2 or 'esc to interrupt' in screen2:
        raise Refused(f"{w}: screen changed while checking; not idle")
    st = host.git(wt, 'status', '--porcelain')
    if st.returncode:
        raise Refused(f"{w}: git status failed in {wt}")
    if st.stdout.strip():
        raise Refused(f"{w}: worktree {wt} has uncommitted or untracked changes")
    branch = host.git(wt, 'symbolic-ref', '--short', '-q', 'HEAD').stdout.strip()
    if not branch:
        raise Refused(f"{w}: detached HEAD in {wt}; no upstream to compare")
    up = host.git(wt, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}')
    if up.returncode or not up.stdout.strip():
        raise Refused(f"{w}: {branch} has no upstream; cannot prove its commits are pushed")
    # #451: a local merge of origin/main is not unpushed work; count only the branch's own commits
    ahead = host.git(wt, *gitahead.unpushed_args())
    if ahead.returncode or not ahead.stdout.strip().isdigit():
        raise Refused(f"{w}: cannot count commits ahead of {up.stdout.strip()}")
    if int(ahead.stdout) > 0:
        raise Refused(f"{w}: {ahead.stdout.strip()} commit(s) ahead of {up.stdout.strip()} and origin/main")
    cg = host.cgroup(apid)
    if cg is None:
        raise Refused(f"{w}: cannot read the cgroup of Claude pid {apid}")
    procs = host.processes() if procs is None else procs
    mine = [pid for pid, pcg, cwd, anc in procs
            if pid in (apid, p['pid']) or pcg == cg or apid in anc or p['pid'] in anc
            or (cwd and (cwd == wt or cwd.startswith(wt.rstrip('/') + '/')))]
    for pid in mine:
        try:
            busy = host.uses_slot(pid)
        except Refused as e:
            raise Refused(f"{w}: {e} (it belongs to this worker)")
        if busy:
            raise Refused(f"{w}: test-slot process {pid} belongs to this worker")
    head = host.git(wt, 'rev-parse', 'HEAD').stdout.strip()
    return dict(window=w, pane=p['pane'], session=p['session'], worktree=wt, branch=branch,
                head=head, agent_pid=apid, cgroup=cg)


def park_one(host, p, dry_run=False, procs=None, log=print):
    """Check, record, /exit and confirm. Returns the registry entry; raises Refused."""
    facts = check_worker(host, p, procs)
    entry = dict(window=facts['window'], pane=facts['pane'], session=facts['session'],
                 worktree=facts['worktree'], branch=facts['branch'],
                 pr=pr_of_worktree(host, facts['window'], facts['worktree'], facts['branch']),
                 head=facts['head'], parked_at=et_now())
    if dry_run:
        log(f"would park {entry['window']} ({entry['pane']}, {entry['branch']} @ {entry['head'][:8]}, PR {entry['pr'] or '-'})")
        return entry
    old = upsert(entry)
    try:
        host.tell(facts['pane'], '/exit')
    except Exception as e:
        restore_window(entry['window'], old)
        raise Refused(f"{entry['window']}: /exit not sent ({e}); not parked")
    deadline = host.now() + EXIT_WAIT
    while host.now() < deadline:
        if not host.pid_alive(facts['agent_pid']):
            note = ''
            if host.pane_alive(facts['pane']):
                note = f"; its shell stays open in pane {facts['pane']}"
            log(f"parked {entry['window']} ({entry['branch']} @ {entry['head'][:8]}, PR {entry['pr'] or '-'}){note}")
            return entry
        host.sleep(1)
    restore_window(entry['window'], old)
    raise Refused(f"{entry['window']}: sent /exit but Claude pid {facts['agent_pid']} is still running "
                  f"after {EXIT_WAIT:.0f}s; not parked")


def candidates(host):
    """Platform-session panes, longest idle (oldest activity) first."""
    ps = [p for p in host.panes() if p['session'] == SESSION]
    return sorted(ps, key=lambda p: p['activity'])


def park_main(argv=None, host=None, log=print):
    ap = argparse.ArgumentParser(prog='swarm-park-slice', description=
        'Park idle platform Claudes: record them in ~/var/swarm-parked.tsv, then /exit. '
        'swarm-resume brings one back.')
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('window', nargs='?', help='park this agents-session window')
    g.add_argument('--if-pressure', action='store_true',
                   help='park longest-idle eligible workers only until swarm-workers.slice has enough headroom')
    g.add_argument('--all-idle', action='store_true', help='MANUAL ONLY: park every eligible idle worker')
    ap.add_argument('--need', type=int, default=0, metavar='MB', help='headroom wanted with --if-pressure (min 700)')
    ap.add_argument('--dry-run', action='store_true', help='check and report; send nothing, write nothing')
    a = ap.parse_args(argv)
    if a.all_idle and not (sys.stdin.isatty() or os.environ.get('SWARM_PARK_MANUAL') == '1'):
        log('refused: --all-idle is manual only (run it from a terminal)')
        return 2
    try:
        host = host or Host()
    except ImportError as e:
        log(f'refused: cannot import tangentswarm ({e})')
        return 1
    with flocked('park.lock', timeout=900) as got:
        if not got:
            log('refused: another swarm-park has held the park lock for 15 min')
            return 1
        try:
            if a.window:
                p = next((p for p in host.panes() if p['window'] == a.window), None)
                if not p:
                    raise Refused(f"{a.window}: no such window in tmux session {SESSION}")
                park_one(host, p, a.dry_run, log=log)
                return 0
            target = max(PRESSURE_FLOOR_MB, a.need) * MB
            room = headroom(host)
            if a.if_pressure and room >= target:
                log(f"headroom fine: {room // MB} MB under {SLICE} MemoryHigh (want {target // MB} MB); parked nothing")
                return 0
            procs = host.processes()
            parked, skipped = [], []
            for p in candidates(host):
                if a.if_pressure and room >= target:
                    break
                try:
                    if a.if_pressure:
                        _, apid = host.agent(p['pane'])
                        if apid and not in_slice(host.cgroup(apid)):
                            raise Refused(f"{p['window']}: not in {SLICE}; parking it frees no slice headroom")
                    park_one(host, p, a.dry_run, procs=procs, log=log)
                    parked.append(p['window'])
                    if a.if_pressure and not a.dry_run:
                        room = wait_for_room(host, room)
                except Refused as e:
                    skipped.append(str(e))
                    if a.if_pressure and not a.dry_run:
                        room = headroom(host)
            for s in skipped:
                log(f'skipped {s}')
            if a.if_pressure:
                if a.dry_run:
                    log(f"dry run: headroom {room // MB} MB (want {target // MB} MB); would park, in this order, "
                        f"until there is room: {' '.join(parked) or '-'}")
                    return 0
                if room >= target:
                    log(f"headroom {room // MB} MB (want {target // MB} MB); parked {len(parked)}: {' '.join(parked) or '-'}")
                    return 0
                log(f"insufficient eligible capacity: headroom {room // MB} MB, want {target // MB} MB; "
                    f"parked {len(parked)}: {' '.join(parked) or '-'}")
                return 3
            log(f"parked {len(parked)}: {' '.join(parked) or '-'}")
            return 0
        except Refused as e:
            log(f'refused: {e}')
            return 1


def wait_for_room(host, before, timeout=15.0):
    """Memory from an exited scope is released shortly after; poll until it shows."""
    deadline = host.now() + timeout
    room = headroom(host)
    while room <= before and host.now() < deadline:
        host.sleep(1)
        room = headroom(host)
    return room


# ---------------------------------------------------------------------------
# resuming

READY_WAIT = 180.0


def read_message(path):
    try:
        text = Path(path).read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as e:
        raise Refused(f"message file {path}: {e}")
    text = text.strip()
    if not text:
        raise Refused(f"message file {path} is empty")
    if len(text) > MESSAGE_MAX:
        raise Refused(f"message file {path} is {len(text)} chars; max {MESSAGE_MAX}")
    if '\n' in text or any(ord(c) < 32 and c != '\t' for c in text):
        raise Refused(f"message file {path} has newlines or control characters; put it on one line "
                      "(each newline would submit a separate prompt)")
    return text.replace('\t', ' ')


def resolve(host, key):
    """Return (window, worktree, branch, entry or None) for a window name, PR number,
    <repo>#<N> key, or branch slug. tangentswarm #251/#305: the lookup lives in
    tangentswarm.resume_resolve (it finds worktrees in every repo under ~/ver)."""
    return resume_resolve.resolve(host, key, sys.modules[__name__])

def scoped_command(window, unique=None, resume=True):
    """The launch line typed into the worker's shell: Claude in its own scope in SLICE.
    Fresh by default for new work; --continue only when resuming."""
    unit = f"swarm-{window}-{unique or uuid.uuid4().hex[:10]}"
    argv = [f'XDG_RUNTIME_DIR={RUNTIME_DIR}', 'systemd-run', '--user', f'--slice={SLICE}', '--scope',
            f'--unit={unit}', '--', str(CLAUDE)] + (['--continue'] if resume else [])
    return argv, unit


def launch_line(argv):
    """shlex-quoted, but the leading VAR=value assignment stays a bash prefix assignment."""
    return argv[0] + ' ' + shlex.join(argv[1:]) if '=' in argv[0] else shlex.join(argv)


def live_pane(host, window):
    """The agents-session pane dict of window (plus 'agent'), or None if there is no such window.
    Found by session and exact name only, wherever its shell is. Refuses duplicate names."""
    mine = [p for p in host.panes() if p['session'] == SESSION and p['window'] == window]
    if len({p['window_index'] for p in mine}) > 1:
        raise Refused(f"{window}: {len({p['window_index'] for p in mine})} windows have this name; "
                      "not launching another")
    for p in mine:
        agent, _ = host.agent(p['pane'])
        return dict(p, agent=agent)
    return None


def _in_tree(path, top):
    """True when path is the worktree top or a folder inside it (never a sibling copy such as
    platform.x-v2 of platform.x)."""
    if not path or not top:
        return False
    path, top = os.path.realpath(path), os.path.realpath(top)
    return path == top or path.startswith(top.rstrip('/') + '/')


def worktree_window(host, wt, want):
    """The agents window to start the worker of worktree wt in (tangentswarm #404): one
    worktree has one window. When a window of the agents session already has its pane in wt,
    that window is used, never a second one: want itself when it is there, else a window
    named <code>-<PR>- as want is, else the first one by window_sort_key (a <code>-<PR>-<branch>
    name before an unprefixed one, so the swarm's watchers find it). With no window in wt (or
    no agents session yet), want. platform #458-#463: a start with no PR number named a second
    window by the bare branch slug while mn-<PR>-<slug> still ran in the same worktree."""
    try:
        panes = host.panes()
    except Refused:
        return want  # no agents session: new_shell makes it
    names = {p['window'] for p in panes
             if p['session'] == SESSION and not p.get('dead') and _in_tree(p.get('path'), wt)}
    if not names or want in names:
        return want
    parsed = parse_window_name(want)
    pre = f"{parsed[0]}-{parsed[1]}-" if parsed else None
    same = sorted(n for n in names if pre and n.startswith(pre))
    return (same or sorted(names, key=lambda n: (parse_window_name(n) is None, window_sort_key(n))))[0]


def idle_shell_problem(host, p, wt):
    """None if pane dict p is an idle bash shell at an empty prompt in wt, else why not."""
    if p.get('dead'):
        return f"pane {p['pane']} is dead"
    if p.get('panes', 1) != 1:
        return f"{p['panes']} panes in the window"
    if p.get('agent'):
        return f"runs {p['agent']}"
    return host.shell_problem(p['pane'], wt)


def wait_shell(host, pane, wt):
    """Wait for a just-created shell to reach its prompt in wt; None or why not."""
    deadline = host.now() + SHELL_WAIT
    why = 'no prompt'
    while host.now() < deadline:
        why = host.shell_problem(pane, wt, first=True)
        if why is None:
            return None
        host.sleep(0.5)
    return why


def pretrust(wt, agent='claude', log=None, trust_fn=None):
    """tangentswarm #549: trust worktree wt for agent before its launch line is typed. Every
    swarm launch path calls this (a start, a resume, a revive): only worktrees.spawn_agent did,
    and a worker in a repo whose root was never trusted sat at "Do you trust this folder?".
    Never raises (trust.pretrust): a config that cannot be updated is a warning in the result,
    and wait_ready then names the trust screen. Returns the trust result."""
    from . import trust
    res = (trust_fn or trust.pretrust)(agent, str(wt))
    if log and res.get('warning'):
        log(f"trust: {wt}: {res['warning']}")
    return res


TRUST_BLOCK = 'agent is on the trust_prompt screen'  # agents.AgentBlocked's words (stuck.BLOCKED_RE)


def trust_block(text, agent='claude'):
    """The why of a screen that shows the agent's trust prompt, else None. The words are those
    of agents.AgentBlocked, so stuck.screen_of names the screen and its hint."""
    from . import agents
    blocked = agents.blocking_screen(text or '', agent)
    if not blocked or blocked.get('kind') != 'trust_prompt':
        return None
    return f"{TRUST_BLOCK}; nothing sent ({blocked['hint']})"


def trust_blocked(why):
    """True when a not-ready reason (wait_ready, send_brief, a brief_error) names the trust prompt."""
    return TRUST_BLOCK in str(why or '')


def shell_for(host, window, wt, existing=None):
    """Pane of an idle bash shell for window in wt: the existing window's shell if it is idle
    and in wt, else a new shell window. Raises Refused for a busy or wrong-directory window."""
    if existing:
        why = idle_shell_problem(host, existing, wt)
        if why:
            raise Refused(f"{window}: window exists in pane {existing['pane']} but is not an idle shell "
                          f"in {wt} ({why}); not launching into it")
        return existing['pane'], True
    pane = host.new_shell(window, wt)
    why = wait_shell(host, pane, wt)
    if why:
        raise Refused(f"{window}: new shell {pane} not ready in {wt} ({why}); not launching")
    return pane, False


def resume_main(argv=None, host=None, log=print):
    ap = argparse.ArgumentParser(prog='swarm-resume', description=
        'Resume a parked (or surviving) worker of any board repo (platform, tangentswarm, '
        'methodology, minbot, ...) with claude --continue (a fresh claude when the worktree '
        'has no saved session) in its own '
        'swarm-workers.slice scope, typed into the window\'s persistent bash shell in the '
        'agents tmux session (an idle shell is reused; a busy or wrong-directory one is refused).')
    ap.add_argument('target', nargs='?', help='window name, PR number (324 or #324), <repo>#<N> or '
                    '<owner>/<repo>#<N> (tangentswarm#173, methodology#12, minbot#7) or branch slug')
    ap.add_argument('message_file', nargs='?', help='one-line message to submit once the prompt is ready')
    ap.add_argument('--list', action='store_true', help='print parked entries')
    ap.add_argument('--force', action='store_true', help='launch even with under 400 MB of headroom')
    ap.add_argument('--dry-run', action='store_true', help='resolve and check; launch nothing')
    a = ap.parse_args(argv)
    if a.list:
        rows = read_registry()
        for r in rows:
            log('\t'.join(r[k] for k in FIELDS))
        if not rows:
            log('(nothing parked)')
        return 0
    if not a.target:
        ap.print_usage()
        return 2
    try:
        host = host or Host()
    except ImportError as e:
        log(f'refused: cannot import tangentswarm ({e})')
        return 1
    try:
        message = read_message(a.message_file) if a.message_file else None
        window, wt, branch, entry = resolve(host, a.target)
        with flocked(resume_lock(window), blocking=False) as got:
            if not got:
                raise Refused(f"{window}: another swarm-resume of this window is running")
            existing = live_pane(host, window)
            if existing and existing['agent'] == 'claude':
                log(f"{window}: already live in pane {existing['pane']}; not launching another")
                if entry and not a.dry_run:
                    remove_window(window)
                return 0
            if existing and existing['agent']:
                raise Refused(f"{window}: window exists in pane {existing['pane']} but runs "
                              f"{existing['agent']}, not Claude; not launching into it")
            if not Path(wt).is_dir():
                raise Refused(f"{window}: worktree {wt} is gone")
            cur = host.git(wt, 'symbolic-ref', '--short', '-q', 'HEAD').stdout.strip()
            if cur != branch:
                raise Refused(f"{window}: {wt} is on {cur or 'a detached HEAD'}, expected {branch}")
            if existing:
                why = idle_shell_problem(host, existing, wt)
                if why:
                    raise Refused(f"{window}: window exists in pane {existing['pane']} but is not an idle "
                                  f"shell in {wt} ({why}); not launching into it")
            room = headroom(host)
            if room < RESUME_PARK_NEED_MB * MB and not a.dry_run:
                log(f"headroom {room // MB} MB; asking swarm-park for {RESUME_PARK_NEED_MB} MB")
                host.run_park(RESUME_PARK_NEED_MB)
                room = headroom(host)
            if room < RESUME_MIN_MB * MB:
                if not a.force:
                    log(f"held: {window} needs {RESUME_MIN_MB} MB under {SLICE} MemoryHigh, have {room // MB} MB "
                        "(--force to launch anyway)")
                    return 3
                log(f"--force: launching with {room // MB} MB headroom")
            from . import cloudworkers, parking  # tangentswarm #1062: never a local session beside a cloud run
            repo = parking._repo_of(wt)
            # the number: a parked -vN copy is on another branch than its PR
            pr = (entry or {}).get('pr') or resume_resolve.split_repo_key(a.target.lstrip('#'))[1] \
                or pr_of_worktree(host, window, wt, branch)
            why = cloudworkers.blocks_wake(repo, branch, pr) if repo else None
            if why:
                raise Refused(f"{window}: {why}")
            # tangentswarm #498: a worktree with no saved Claude session gets a fresh Claude.
            # "claude --continue" exits there at once ("No conversation found to continue").
            argv_, unit = scoped_command(window, resume=has_session(wt))
            line = launch_line(argv_)
            if a.dry_run:
                where = f"its idle shell {existing['pane']}" if existing else 'a new shell window'
                log(f"would type into {where} in {wt}: {line}")
                return 0
            pane, reused = shell_for(host, window, wt, existing)
            pretrust(wt, log=log)  # tangentswarm #549: before the launch line
            host.type_line(pane, line)
            log(f"launched {window} in {'reused' if reused else 'new'} shell pane {pane} as {unit}"
                + ('' if '--continue' in argv_ else ' (no saved session: a fresh Claude)'))
            ok, why = wait_ready(host, pane, unit, wt=wt)
            if not ok:
                log(f"failed: {window}: {why}; registry entry kept")
                return 1
            if entry:
                remove_window(window)
            log(f"{window} ready in pane {pane} ({unit})")
            if message:
                try:
                    host.tell(pane, message)
                except Exception as e:
                    log(f"message not sent to {window}: {e}")
                    return 1
                log(f"sent message to {window}")
            return 0
    except Refused as e:
        log(f'refused: {e}')
        return 1


def has_session(wt):
    """True when Claude has a saved session (a transcript under ~/.claude/projects) for
    worktree wt, so "claude --continue" has a conversation to continue (tangentswarm #498)."""
    from . import slots
    return slots.latest_session(wt) is not None


def pane_folder(host, pane):
    """The folder that the foreground process of pane runs in, or None."""
    try:
        st = host.shell_state(pane)
    except Exception:
        return None
    return st[1] if st and len(st) > 1 and st[1] else None


def answer_trust(host, pane, wt=None):
    """tangentswarm #585: answer the trust prompt of pane with Yes (trustprompt: only for a
    swarm worker tree, one answer at a time per pane), logged. wt: the worktree of the launch;
    without it, the folder of the pane. Returns trustprompt.answer's result. Never raises: an
    answer that could not be tried is a result that is not answered."""
    from . import trustprompt
    try:
        res = trustprompt.answer(lambda: host.screen(pane)[0], lambda k: host.send_key(pane, k), host.sleep,
                                 pane=pane, wt=wt or pane_folder(host, pane))
    except Exception as e:
        res = dict(answered=False, refused=False, keys=[], why=f"{type(e).__name__}: {str(e)[:160]}")
    trustprompt.log(res, pane, 'launch')
    return res


def wait_ready(host, pane, unit, wt=None):
    """Wait for Claude, launched from the pane's shell, to reach an empty prompt in its scope.
    Claude exiting back to the shell (or never leaving it) fails fast; the shell is left open.
    wt: the worktree of the launch, for the answer of a trust prompt (tangentswarm #585)."""
    from . import trustprompt
    deadline = host.now() + READY_WAIT
    started, quiet_until = False, host.now() + SHELL_WAIT
    answered = False  # the resume dialog is answered once per wait (a failure is logged once)
    trust_answered = False  # the trust prompt is answered once per wait
    while host.now() < deadline:
        if not host.pane_alive(pane):
            return False, f"pane {pane} closed before Claude was ready"
        agent, apid = host.agent(pane)
        if agent == 'claude' and apid:
            started = True
            text, blank = host.screen(pane)
            if not blank and not answered and resumedialog.on_dialog(text):  # tangentswarm #476: once
                answered = True
                res = resumedialog.answer(lambda: host.screen(pane)[0], lambda k: host.send_key(pane, k),
                                          host.sleep, pane=pane)
                resumedialog.log(res, pane, 'swarm-resume')
                text, blank = host.screen(pane)
            if not blank:
                # tangentswarm #549: the trust prompt never goes away by itself. tangentswarm
                # #585: the swarm answers it once (Yes, for a swarm worker tree) and waits on for
                # the prompt. A prompt that it may not answer, that stays, or that comes back is
                # a failed launch at once, with its name, not 180 s of waiting and a blank worker.
                why = trust_block(text)
                if why:
                    said = 'it came back after the answer'
                    if not trust_answered:
                        trust_answered = True
                        res = answer_trust(host, pane, wt)
                        if res is None or res['answered']:
                            host.sleep(2)
                            continue
                        said = trustprompt.note(res)
                    return False, f"{pane}: {why}; {said}"
            if blank:
                cg = host.cgroup(apid) or ''
                if not cg.endswith(f'/{unit}.scope') or f'/{SLICE}/' not in cg:
                    return False, f"Claude pid {apid} runs in {cg or 'an unknown cgroup'}, not {SLICE}/{unit}.scope"
                return True, ''
        else:
            st = host.shell_state(pane)
            at_shell = st is not None and st[0] in SHELL_NAMES
            if not at_shell:
                started = True
            elif started:
                return False, f"Claude exited back to the shell in pane {pane} before it was ready"
            elif host.now() >= quiet_until:
                return False, f"the launch line never left the shell in pane {pane}"
        host.sleep(2)
    return False, f"no ready Claude prompt in pane {pane} after {READY_WAIT:.0f}s"


def main(argv=None):
    """python -m tangentswarm.swarm_parking park|resume [args]: bin/swarm-park, bin/swarm-resume."""
    argv = list(sys.argv[1:] if argv is None else argv)
    cmds = {'park': park_main, 'resume': resume_main}
    if not argv or argv[0] not in cmds:
        print('usage: python -m tangentswarm.swarm_parking park|resume [args]', file=sys.stderr)
        return 2
    return cmds[argv[0]](argv[1:])


if __name__ == '__main__':
    sys.exit(main())
