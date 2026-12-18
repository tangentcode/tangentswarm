"""Local Staging test runner for the platform board (reversible option).

Controlled by SWARM_STAGING_TEST_MODE ('local' | 'github', default 'github'), or
~/.local/state/swarm-flow/test-mode when the env var is unset. Applies ONLY to
tangentcode/platform (unless SWARM_LOCAL_TESTS_REPOS overrides).

Runs platform's scripts/affected-tests sequentially inside ~/bin/test-slot
(one slot, hard cgroup memory cap, nice 10, idle IO) in a dedicated detached
worktree so active worker checkouts are never disturbed.
"""
from __future__ import annotations

import argparse
import hashlib
import fcntl
import importlib.util
from importlib.machinery import SourceFileLoader
import json
import os
import re
from pathlib import Path
import signal
import subprocess
import sys
import time

MODE_ENV = 'SWARM_STAGING_TEST_MODE'
MODE_FILE = Path.home() / '.local/state/swarm-flow/test-mode'
STATE_DIR = Path.home() / '.local/state/swarm-flow/local-tests'
WORKTREE = Path.home() / '.local/state/swarm-flow/local-ci-worktree'
PLATFORM_REPO = Path.home() / 'ver/platform'
TEST_SLOT = Path.home() / 'bin/test-slot'
RUN_TIMEOUT = int(os.environ.get('SWARM_LOCAL_TEST_TIMEOUT', '1800'))
LOCAL_REPOS = frozenset(
    os.environ.get('SWARM_LOCAL_TESTS_REPOS', 'tangentcode/platform').split()
)


def mode(repo: str = 'tangentcode/platform') -> str:
    """'local' or 'github'. Only repos in LOCAL_REPOS can use 'local'."""
    if repo not in LOCAL_REPOS:
        return 'github'
    env_val = os.environ.get(MODE_ENV, '').strip().lower()
    if env_val in ('local', 'github'):
        return env_val
    try:
        file_val = MODE_FILE.read_text().strip().lower()
        if file_val in ('local', 'github'):
            return file_val
    except OSError:
        pass
    return 'github'


def is_local(repo: str = 'tangentcode/platform') -> bool:
    return mode(repo) == 'local'


def state_path(head: str, state_dir: Path | None = None) -> Path:
    return (state_dir or STATE_DIR) / f'{head}.json'


def read_state(head: str, state_dir: Path | None = None) -> dict | None:
    p = state_path(head, state_dir)
    try:
        d = json.loads(p.read_text())
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def write_state(head: str, data: dict, state_dir: Path | None = None) -> None:
    d = state_dir or STATE_DIR
    d.mkdir(parents=True, exist_ok=True)
    p = state_path(head, d)
    tmp = p.with_name(f'{p.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    os.replace(tmp, p)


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


def verdict(repo: str, head: str, state_dir: Path | None = None,
            now: float | None = None) -> tuple[str, dict | None]:
    """('pass' | 'fail' | 'running' | 'missing', state_or_None)."""
    st = read_state(head, state_dir)
    if not st or st.get('repo') != repo:
        return 'missing', None
    status = st.get('status')
    if status in ('pass', 'fail'):
        return status, st
    if status == 'running':
        t = time.time() if now is None else now
        pid = st.get('pid')
        started = st.get('started', t)
        if pid and not _pid_alive(pid):
            st['status'] = 'fail'
            st['finished'] = int(t)
            st['error'] = f'local test runner (pid {pid}) exited unexpectedly'
            write_state(head, st, state_dir)
            return 'fail', st
        if t - started > RUN_TIMEOUT:
            if pid and _pid_alive(pid):
                try:
                    os.killpg(os.getpgid(pid), signal.SIGTERM)
                except OSError:
                    pass
            st['status'] = 'fail'
            st['finished'] = int(t)
            st['error'] = f'local tests timed out after {RUN_TIMEOUT // 60} min'
            write_state(head, st, state_dir)
            return 'fail', st
        return 'running', st
    return 'missing', None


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
        text = Path(st['log']).read_text(errors='replace')
        return text[-max_chars:]
    except OSError:
        return ''


def gate_rows(rows: list, repo: str, head: str, state_dir: Path | None = None) -> list:
    """When local tests passed on head, satisfy hr-gate row 5 ('5 CI green (Linux)')."""
    kind, st = verdict(repo, head, state_dir)
    if kind != 'pass':
        return rows
    out = []
    for name, ok, why in rows:
        if name.startswith('5 ') and not ok:
            out.append((name, True, f'local tests passed on {head[:8]}: {summary(st)}'))
        else:
            out.append((name, ok, why))
    return out


def start(repo: str, pr: int, head: str, branch: str = '',
          state_dir: Path | None = None) -> dict:
    """Spawn a detached local test run for (repo, pr, head) if not already running."""
    d = state_dir or STATE_DIR
    d.mkdir(parents=True, exist_ok=True)
    kind, cur = verdict(repo, head, d)
    if kind == 'running' and cur:
        return cur
    stamp = time.strftime('%Y%m%d-%H%M%S', time.gmtime())
    log_path = d / f'{head[:8]}-{stamp}.log'
    now = int(time.time())
    st = {
        'repo': repo,
        'pr': int(pr),
        'head': head,
        'branch': branch or '',
        'status': 'running',
        'pid': None,
        'started': now,
        'groups': [],
        'current_group': 'preparing worktree',
        'log': str(log_path),
    }
    write_state(head, st, d)
    cmd = [
        sys.executable, '-m', 'tangentswarm.localtests', 'run',
        '--repo', repo, '--pr', str(pr), '--head', head,
        '--branch', branch or '', '--log', str(log_path),
        '--state-dir', str(d),
    ]
    env = dict(os.environ)
    # Ensure PYTHONPATH includes our tangentswarm checkout
    src_root = str(Path(__file__).resolve().parent.parent)
    pp = env.get('PYTHONPATH', '')
    if src_root not in pp.split(':'):
        env['PYTHONPATH'] = f'{src_root}:{pp}' if pp else src_root
    with open(log_path, 'ab') as lf:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=lf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=env,
        )
    st['pid'] = proc.pid
    write_state(head, st, d)
    return st



DEPS_DIR = Path.home() / '.local/state/swarm-flow/local-test-deps'


NESTED_PACKAGES = ('svc/mcp', 'api/ts')


def _use_lockfile_node_modules(wt: Path, log_fp) -> None:
    """Point the test worktree at node_modules installed from its own package-lock.json."""
    _link_lockfile_modules(wt, wt, '', log_fp)
    for sub in NESTED_PACKAGES:
        if (wt / sub / 'package-lock.json').exists():
            _link_lockfile_modules(wt / sub, wt, sub, log_fp)


def _link_lockfile_modules(pkg: Path, wt: Path, sub: str, log_fp) -> None:
    lock = pkg / 'package-lock.json'
    if not lock.exists():
        raise RuntimeError(f'no package-lock.json in {wt}')
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()[:16]
    prefix = (sub.replace('/', '-') + '-') if sub else ''
    cache = DEPS_DIR / f'{prefix}{digest}'
    marker = cache / '.installed'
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
        subprocess.run(
            [str(TEST_SLOT), 'npm', 'ci', '--no-audit', '--no-fund'],
            cwd=cache, stdout=log_fp, stderr=subprocess.STDOUT, check=True,
        )
        marker.write_text(digest + '\n')
    nm = pkg / 'node_modules'
    target = cache / 'node_modules'
    if nm.is_symlink() or nm.exists():
        if nm.is_symlink() and nm.resolve() == target.resolve():
            return
        if nm.is_symlink() or nm.is_file():
            nm.unlink()
        else:
            raise RuntimeError(f'{nm} is a real directory; not replacing it')
    nm.symlink_to(target)


def _prepare_worktree(head: str, branch: str, log_fp) -> Path:
    repo = PLATFORM_REPO
    wt = WORKTREE
    # Fetch commit if missing
    has = subprocess.run(['git', '-C', str(repo), 'cat-file', '-e', f'{head}^{{commit}}'],
                         capture_output=True)
    if has.returncode != 0:
        fetch_args = ['git', '-C', str(repo), 'fetch', 'origin']
        if branch:
            fetch_args.append(branch)
        r = subprocess.run(fetch_args, stdout=log_fp, stderr=subprocess.STDOUT)
        if r.returncode != 0:
            subprocess.run(['git', '-C', str(repo), 'fetch', 'origin'],
                           stdout=log_fp, stderr=subprocess.STDOUT, check=True)
    # Also keep origin/main fresh enough for merge-base
    subprocess.run(['git', '-C', str(repo), 'fetch', 'origin', 'main'],
                   stdout=log_fp, stderr=subprocess.STDOUT)
    if not (wt / '.git').exists():
        wt.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', '-C', str(repo), 'worktree', 'add', '--detach', str(wt), head],
                       stdout=log_fp, stderr=subprocess.STDOUT, check=True)
    else:
        subprocess.run(['git', '-C', str(wt), 'checkout', '--detach', '--force', head],
                       stdout=log_fp, stderr=subprocess.STDOUT, check=True)
        subprocess.run(
            ['git', '-C', str(wt), 'clean', '-fd', '-e', 'node_modules', '-e', '.venv',
             '-e', 'api/ts/node_modules', '-e', 'svc/mcp/node_modules'],
            stdout=log_fp, stderr=subprocess.STDOUT, check=True,
        )
    # Install this commit's lockfile, the way GitHub web.yml runs npm ci.
    # Do not reuse ~/ver/platform/node_modules: that copy can hold an older b4.
    _use_lockfile_node_modules(wt, log_fp)
    venv = wt / '.venv'
    if not venv.exists():
        for cand in (
            repo / '.venv',
            Path.home() / 'ver/platform.howto-9c3yo-v6/.venv',
            Path.home() / 'ver/platform.mcp-add-window-commands/.venv',
        ):
            if cand.exists():
                venv.symlink_to(cand)
                break
    return wt


def _load_affected_tests(wt: Path):
    script = wt / 'scripts/affected-tests'
    loader = SourceFileLoader('affected_tests', str(script))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _append_tsv(st: dict, state_dir: Path) -> None:
    tsv = state_dir / 'results.tsv'
    ts_utc = time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(st.get('finished') or time.time()))
    groups_s = ','.join(g['name'] for g in st.get('groups') or []) or 'none'
    line = '\t'.join([
        ts_utc,
        f"#{st.get('pr')}",
        (st.get('head') or '')[:8],
        st.get('branch') or '',
        st.get('status') or '?',
        f"{st.get('duration_s', 0):.1f}s",
        groups_s,
        st.get('load_before') or '',
        st.get('load_after') or '',
        st.get('log') or '',
    ]) + '\n'
    with open(tsv, 'a') as f:
        f.write(line)


def _wake_cascade(pr: int, status: str) -> None:
    try:
        from . import advance
        advance.flag_rerun(by=f'localtests #{pr} {status}')
        advance.queue_cascade()
    except Exception:
        pass


def run_once(repo: str, pr: int, head: str, branch: str = '',
             log_path: str | None = None, state_dir: Path | None = None) -> int:
    d = state_dir or STATE_DIR
    d.mkdir(parents=True, exist_ok=True)
    lp = Path(log_path) if log_path else d / f"{head[:8]}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}.log"
    lock_path = d / 'runner.lock'
    t0_all = time.time()
    load_before, mem_before = _load_mem_snapshot()
    st = read_state(head, d) or {}
    st.update({
        'repo': repo,
        'pr': int(pr),
        'head': head,
        'branch': branch or '',
        'status': 'running',
        'pid': os.getpid(),
        'started': st.get('started') or int(t0_all),
        'groups': [],
        'current_group': 'waiting for runner lock',
        'log': str(lp),
        'load_before': load_before,
        'mem_before': mem_before,
    })
    write_state(head, st, d)

    with open(lock_path, 'w') as lf, open(lp, 'a') as log_fp:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            print(f"=== localtests start: {repo}#{pr} {head[:8]} ({branch}) ===", file=log_fp, flush=True)
            print(f"load_before={load_before} | {mem_before}", file=log_fp, flush=True)
            st['current_group'] = 'preparing worktree'
            write_state(head, st, d)
            wt = _prepare_worktree(head, branch, log_fp)

            env_base = dict(os.environ)
            env_base['CARGO_TARGET_DIR'] = str(PLATFORM_REPO / 'tools/mna/target')
            env_base['CARGO_BUILD_JOBS'] = '2'
            venv_py = wt / '.venv/bin/python'
            if venv_py.exists():
                env_base['MN_TEST_PY'] = str(venv_py)

            mod = _load_affected_tests(wt)
            paths = mod.changed('origin/main', wt)
            groups, notes = mod.plan(paths, wt)
            # Match the GitHub Staging workflows this step replaces: web.yml, rs.yml, mna.yml.
            # scripts/affected-tests also selects local-only suites, including the api
            # unittests, which fail on main itself and are not part of that gate.
            staging_groups = {'vitest', 'api-docs', 'rs', 'ptw-ref', 'ci', 'mna', 'mna-diagram'}
            skipped = [g.name for g in groups if g.name not in staging_groups]
            groups = [g for g in groups if g.name in staging_groups]
            st['changed_paths'] = len(paths)
            st['notes'] = list(notes)
            print(f"changed_paths={len(paths)} selected={[g.name for g in groups]}", file=log_fp, flush=True)
            if skipped:
                print(f"  skipped local-only groups not in GitHub Staging: {skipped}", file=log_fp, flush=True)
            for note in notes:
                print(f"  note: {note}", file=log_fp, flush=True)

            failed_group = None
            error = None
            for g in groups:
                st['current_group'] = g.name
                write_state(head, st, d)
                cmd_str = g.shell()
                print(f"\n--- [{g.name}] {cmd_str} ---", file=log_fp, flush=True)
                t0 = time.time()
                argv = [str(TEST_SLOT)] + list(g.argv) if TEST_SLOT.exists() else list(g.argv)
                log_fp.flush()
                group_offset = log_fp.tell()
                r = subprocess.run(
                    argv,
                    cwd=wt / g.cwd,
                    env={**env_base, **g.env},
                    stdout=log_fp,
                    stderr=subprocess.STDOUT,
                )
                if r.returncode != 0 and g.name == 'vitest':
                    log_fp.flush()
                    with open(log_fp.name, errors='replace') as reader:
                        reader.seek(group_offset)
                        chunk = reader.read()
                    chunk = re.sub(r'\x1b\[[0-9;]*m', '', chunk)
                    failed_files = sorted(set(re.findall(
                        r'^\s*❯\s+(\S+\.(?:test|spec)\.[cm]?[jt]sx?)\s+\(', chunk, re.M)))
                    if failed_files:
                        print(f"--- [vitest] retrying failed files once: {failed_files} ---",
                              file=log_fp, flush=True)
                        retry_argv = ([str(TEST_SLOT)] if TEST_SLOT.exists() else []) + [
                            'npx', 'vitest', 'run', '--maxWorkers=1', '--no-file-parallelism',
                            *failed_files]
                        retry = subprocess.run(
                            retry_argv,
                            cwd=wt / g.cwd,
                            env={**env_base, **g.env},
                            stdout=log_fp,
                            stderr=subprocess.STDOUT,
                        )
                        print(f"--- [vitest] retry exit={retry.returncode} ---",
                              file=log_fp, flush=True)
                        if retry.returncode == 0:
                            r = retry
                dt = round(time.time() - t0, 1)
                ld, mm = _load_mem_snapshot()
                rec_g = {
                    'name': g.name,
                    'cmd': cmd_str,
                    'exit_code': r.returncode,
                    'status': 'pass' if r.returncode == 0 else 'fail',
                    'duration_s': dt,
                    'load': ld,
                }
                st['groups'].append(rec_g)
                print(f"--- [{g.name}] exit={r.returncode} duration={dt}s load={ld} | {mm} ---",
                      file=log_fp, flush=True)
                if r.returncode != 0:
                    failed_group = g.name
                    error = f'{g.name} exited {r.returncode}'
                    break

            load_after, mem_after = _load_mem_snapshot()
            st['current_group'] = None
            st['finished'] = int(time.time())
            st['duration_s'] = round(time.time() - t0_all, 1)
            st['load_after'] = load_after
            st['mem_after'] = mem_after
            st['failed_group'] = failed_group
            st['error'] = error
            st['status'] = 'fail' if failed_group else 'pass'
            write_state(head, st, d)
            _append_tsv(st, d)
            print(f"\n=== localtests {st['status']}: {summary(st)} | load_after={load_after} | {mem_after} ===",
                  file=log_fp, flush=True)
        except Exception as e:
            load_after, mem_after = _load_mem_snapshot()
            st['current_group'] = None
            st['finished'] = int(time.time())
            st['duration_s'] = round(time.time() - t0_all, 1)
            st['load_after'] = load_after
            st['mem_after'] = mem_after
            st['error'] = f'{type(e).__name__}: {e}'
            st['status'] = 'fail'
            write_state(head, st, d)
            _append_tsv(st, d)
            print(f"\n=== localtests ERROR: {st['error']} ===", file=log_fp, flush=True)
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)

    _wake_cascade(pr, st['status'])
    return 0 if st['status'] == 'pass' else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Local platform Staging test runner')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p_run = sub.add_parser('run')
    p_run.add_argument('--repo', default='tangentcode/platform')
    p_run.add_argument('--pr', type=int, required=True)
    p_run.add_argument('--head', required=True)
    p_run.add_argument('--branch', default='')
    p_run.add_argument('--log', default='')
    p_run.add_argument('--state-dir', default='')
    p_st = sub.add_parser('status')
    p_st.add_argument('--repo', default='tangentcode/platform')
    p_st.add_argument('--head', required=True)
    a = ap.parse_args(argv)
    if a.cmd == 'run':
        return run_once(a.repo, a.pr, a.head, a.branch, a.log or None,
                        Path(a.state_dir) if a.state_dir else None)
    kind, st = verdict(a.repo, a.head)
    print(json.dumps({'mode': mode(a.repo), 'verdict': kind, 'state': st}, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
