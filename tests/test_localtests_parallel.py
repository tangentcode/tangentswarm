"""tangentswarm #803: faster local Staging tests: the vitest flag rewrite, the Staging test-slot
env, up to 2 groups at once with their own run tags, pairing and the memory fallback.

Edge cases (AGENTS.md classes):
  1 failure and rollback (classes 3, 6): a failed group stops new groups, its running sibling
    is let finish and recorded (test_a_failed_group_*); an interrupted runner ends the groups
    that run (test_an_interrupted_runner_ends_its_running_groups); the priority hold is gone.
  2 stale or out-of-order events (classes 1, 5): the end of one group kills only its own tag,
    not a sibling that still runs (test_the_end_of_one_group_does_not_kill_its_sibling); the
    memory floor is read again right before each second group (test_low_memory_*).
  3 legacy state: a record with only a run tag (before #803) is still ended by end_all
    (test_end_all_ends_the_run_tag_and_every_group_tag); a waits file without overlaps counts
    as before (tests/test_local_wait_clock.py).
  4 concurrent callers (class 2): mna and mna-diagram never run at once
    (test_mna_and_mna_diagram_never_run_together); the mna session cleanup keeps the
    sessions of a sibling group (test_clear_sessions_keeps_a_sibling_groups_session); two
    test runs on one host never end each other's children, since every tag here is new
    (#997, test_two_end_all_calls_at_once_leave_each_others_children_alone).
"""
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from runtags import new_tag
from tangentswarm import localtests as L, testslot

PTW = 'tangentcode/platform'
H = 'cafebabe' * 5


class Group:
    def __init__(self, name, argv, cwd='.'):
        self.name, self.argv, self.cwd, self.env = name, argv, cwd, {}

    def shell(self):
        return ' '.join(self.argv)


def runner(monkeypatch, tmp_path, groups, parallel=2, avail=None, slot=False):
    """A run_once with fake groups. parallel: the groups at once; avail: MemAvailable (default
    the floor plus 1G); slot: a test-slot that runs its command."""
    wt = tmp_path / 'wt'
    wt.mkdir(exist_ok=True)
    mod = SimpleNamespace(changed=lambda base, w: ['web/x.ts'], plan=lambda paths, w: (groups, []))
    monkeypatch.setattr(L, '_prepare_worktree', lambda repo, head, branch, log: wt)
    monkeypatch.setattr(L, '_load_affected_tests', lambda w: mod)
    monkeypatch.setattr(L, '_wake_cascade', lambda *a: None)
    monkeypatch.setattr(L, 'suites', lambda repo: None)
    monkeypatch.setattr(L, 'full_only', lambda repo: ())  # tangentswarm #952: every fake group runs, whatever the config drops
    monkeypatch.setattr(L, 'parallel_groups', lambda: parallel)
    floor = L.parallel_mem_floor()
    monkeypatch.setattr(L, 'mem_available', lambda: floor + (1 << 30) if avail is None else avail)
    if slot:
        ts = tmp_path / 'bin/test-slot'
        ts.parent.mkdir(parents=True, exist_ok=True)
        ts.write_text('#!/bin/sh\nexec "$@"\n')
        ts.chmod(0o755)
        monkeypatch.setattr(L, 'TEST_SLOT', ts)
    else:
        monkeypatch.setattr(L, 'TEST_SLOT', tmp_path / 'no-test-slot')
    return wt


# A group that marks itself running, waits a while, notes whether another group ran at the same
# time, and ends. argv: [python, -c, SPAN, dir, name, seconds, exit code].
SPAN = '''
import os, sys, time, pathlib
d, name, secs, rc = pathlib.Path(sys.argv[1]), sys.argv[2], float(sys.argv[3]), int(sys.argv[4])
(d / f'{name}.run').write_text('')
end = time.time() + secs
seen = set()
while time.time() < end:
    seen |= {p.stem for p in d.glob('*.run') if p.stem != name}
    time.sleep(0.02)
(d / f'{name}.with').write_text(' '.join(sorted(seen)))
(d / f'{name}.run').unlink()
sys.exit(rc)
'''


def span(d, name, secs=0.6, rc=0):
    return Group(name, [sys.executable, '-c', SPAN, str(d), name, str(secs), str(rc)])


def ran_with(d, name):
    p = d / f'{name}.with'
    return p.read_text().split() if p.exists() else None


# -- settings and the vitest flag rewrite -----------------------------------------------------

def test_the_defaults_and_config_values(cfg):
    assert L.vitest_workers() == L.DEFAULT_VITEST_WORKERS
    assert L.parallel_groups() == L.DEFAULT_PARALLEL_GROUPS
    assert L.memmax() == L.DEFAULT_MEMMAX
    cfg('[staging_tests]\nvitest_workers = 3\nparallel_groups = 1\nmemmax = "2500M"\n'
        'parallel_mem_floor = "2G"\n')
    assert (L.vitest_workers(), L.parallel_groups(), L.memmax()) == (3, 1, '2500M')
    assert L.parallel_mem_floor() == 2 << 30


def test_bad_config_values_fall_back(cfg):
    """A bad value must not fail every run: the default, or one group at a time."""
    cfg('[staging_tests]\nvitest_workers = "x"\nparallel_groups = "x"\nmemmax = "lots"\n'
        'parallel_mem_floor = "x"\n')
    assert L.vitest_workers() == L.DEFAULT_VITEST_WORKERS and L.parallel_groups() == 1
    assert L.memmax() == L.DEFAULT_MEMMAX
    assert L.parallel_mem_floor() == testslot.parse_size(L.DEFAULT_PARALLEL_MEM_FLOOR)


@pytest.mark.parametrize('argv,want', [
    (['npm', 'run', 'test:run', '--', '--maxWorkers=1', '--no-file-parallelism'],
     ['npm', 'run', 'test:run', '--', '--maxWorkers={n}']),
    (['npx', 'vitest', 'run', '--maxWorkers=1', '--no-file-parallelism', 'api/ts/docs'],
     ['npx', 'vitest', 'run', '--maxWorkers={n}', 'api/ts/docs']),
    (['npx', 'vitest', 'run', '--maxWorkers', '1', '--fileParallelism=false', 'a.test.ts'],
     ['npx', 'vitest', 'run', '--maxWorkers={n}', 'a.test.ts']),
    (['cargo', 'test', '-p', 'mna'], ['cargo', 'test', '-p', 'mna']),  # no vitest flags
])
def test_staging_argv_rewrites_the_vitest_limits(cfg, argv, want):
    cfg('[staging_tests]\nvitest_workers = 3\n')
    n = L.vitest_workers()
    assert L.staging_argv(argv, n) == [w.format(n=n) for w in want]
    assert L.staging_argv(argv, 1) == argv  # one worker: as affected-tests wrote it


def test_the_retry_command_gets_the_staging_workers():
    n = L.vitest_workers()
    cmd = L.retry_argv(['a.test.ts'], n)
    assert f'--maxWorkers={n}' in cmd and '--no-file-parallelism' not in cmd and cmd[-1] == 'a.test.ts'
    assert L.retry_argv(['a.test.ts'], 1)[3:5] == ['--maxWorkers=1', '--no-file-parallelism']


def test_slot_env_asks_for_the_staging_cap_and_workers(cfg):
    cfg('[staging_tests]\nvitest_workers = 3\nmemmax = "2500M"\n')
    env = L.slot_env({'TEST_SLOT_MEMMAX': '2G', 'VITEST_MAX_WORKERS': '1'}, hold='h1')
    assert env[testslot.PRIORITY_ENV] == 'high' and env[testslot.HOLD_ENV] == 'h1'
    assert env['TEST_SLOT_MEMMAX'] == '2500M'
    assert env['VITEST_MAX_WORKERS'] == env['VITEST_MAX_THREADS'] == '3'


def test_a_staging_group_runs_with_the_rewritten_flags(monkeypatch, tmp_path):
    """The group command that reaches test-slot has the Staging vitest workers."""
    out = tmp_path / 'argv'
    g = Group('vitest', [sys.executable, '-c',
                         f'import sys, pathlib; pathlib.Path({str(out)!r}).write_text(" ".join(sys.argv[1:]))',
                         '--maxWorkers=1', '--no-file-parallelism'])
    runner(monkeypatch, tmp_path, [g], slot=True)
    assert L.run_once(PTW, 7, H) == 0
    assert out.read_text().split() == [f'--maxWorkers={L.vitest_workers()}']


# -- groups at once ---------------------------------------------------------------------------

def test_two_groups_run_at_once(monkeypatch, tmp_path):
    d = tmp_path / 'spans'
    d.mkdir()
    runner(monkeypatch, tmp_path, [span(d, 'vitest'), span(d, 'rs')])
    assert L.run_once(PTW, 7, H) == 0
    assert ran_with(d, 'vitest') == ['rs'] and ran_with(d, 'rs') == ['vitest']
    st = L.read_state(PTW, H)
    assert st['status'] == 'pass' and sorted(g['name'] for g in st['groups']) == ['rs', 'vitest']
    assert any(g.get('parallel_with') for g in st['groups'])
    for g in st['groups']:
        assert {'duration_s', 'wait_s', 'exec_s'} <= set(g)
    log = Path(st['log']).read_text()
    assert 'runs together with' in log and 'MemAvailable=' in log
    assert not list(Path(st['log']).parent.glob('*.out'))  # each group's output went into the log


def test_parallel_one_runs_them_one_by_one(monkeypatch, tmp_path):
    d = tmp_path / 'spans'
    d.mkdir()
    runner(monkeypatch, tmp_path, [span(d, 'vitest', 0.3), span(d, 'rs', 0.3)], parallel=1)
    assert L.run_once(PTW, 7, H) == 0
    assert ran_with(d, 'vitest') == [] and ran_with(d, 'rs') == []


def test_low_memory_runs_them_one_by_one(monkeypatch, tmp_path):
    d = tmp_path / 'spans'
    d.mkdir()
    runner(monkeypatch, tmp_path, [span(d, 'vitest', 0.3), span(d, 'rs', 0.3)],
           avail=L.parallel_mem_floor() - 1)
    assert L.run_once(PTW, 7, H) == 0
    assert ran_with(d, 'vitest') == [] and ran_with(d, 'rs') == []
    assert 'below parallel_mem_floor' in Path(L.read_state(PTW, H)['log']).read_text()


def test_mna_and_mna_diagram_never_run_together(monkeypatch, tmp_path):
    """mna-diagram waits for mna; ci, the next group, runs next to mna instead."""
    d = tmp_path / 'spans'
    d.mkdir()
    runner(monkeypatch, tmp_path, [span(d, 'mna', 0.5), span(d, 'mna-diagram', 0.2), span(d, 'ci', 0.2)])
    assert L.run_once(PTW, 7, H) == 0
    assert 'mna-diagram' not in ran_with(d, 'mna') and 'mna' not in ran_with(d, 'mna-diagram')
    assert ran_with(d, 'ci') == ['mna']
    assert L.exclusive('mna', ['mna-diagram']) and not L.exclusive('rs', ['mna'])


def test_a_failed_group_lets_its_sibling_finish_and_starts_no_new_group(monkeypatch, tmp_path):
    """Edge case 1: rs fails while vitest runs; vitest's result is recorded, ci never starts."""
    d = tmp_path / 'spans'
    d.mkdir()
    runner(monkeypatch, tmp_path, [span(d, 'vitest', 0.6), span(d, 'rs', 0.1, rc=3), span(d, 'ci', 0.1)])
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'fail' and st['failed_group'] == 'rs' and st['error'] == 'rs exited 3'
    assert {g['name']: g['status'] for g in st['groups']} == {'rs': 'fail', 'vitest': 'pass'}
    assert ran_with(d, 'ci') is None
    assert st['current_group'] is None


def test_a_failed_group_releases_the_priority_hold(monkeypatch, tmp_path):
    d = tmp_path / 'spans'
    d.mkdir()
    runner(monkeypatch, tmp_path, [span(d, 'vitest', 0.3), span(d, 'rs', 0.1, rc=3)], slot=True)
    assert L.run_once(PTW, 7, H) == 1
    assert testslot.live_holds(testslot.slot_dir()) == []


def test_the_hold_wants_a_slot_for_each_group_at_once(monkeypatch, tmp_path):
    out = tmp_path / 'want'
    probe = ('import json, os, pathlib, sys; '
             'p = pathlib.Path(os.environ["HOME"]) / ".cache/test-slot" / f"priority-{os.environ[\'TEST_SLOT_HOLD\']}.want"; '
             f'pathlib.Path({str(out)!r}).write_text(str(json.loads(p.read_text())["want"]))')
    runner(monkeypatch, tmp_path, [Group('vitest', [sys.executable, '-c', probe]), Group('rs', ['true'])],
           slot=True)
    assert L.run_once(PTW, 7, H) == 0
    assert int(out.read_text()) == L.parallel_groups()


# -- per-group run tags -----------------------------------------------------------------------

DETACH = '''
import os, sys, time
if os.fork():
    sys.exit(0)
os.setsid()
if os.fork():
    os._exit(0)
for fd in (0, 1, 2):
    os.close(fd)
with open(sys.argv[1] + '.tmp', 'w') as f:
    f.write(str(os.getpid()))
os.rename(sys.argv[1] + '.tmp', sys.argv[1])
time.sleep(60)
'''

# Start a detached child, then wait for a file; exit 0 when the child still lives at the end.
# argv: [python, -c, KEEP, detach.py, pidfile, wait-for, done-file, seconds]
KEEP = '''
import os, pathlib, subprocess, sys, time
script, pidfile, wait_for, done, secs = sys.argv[1:6]
subprocess.run([sys.executable, script, pidfile])
p = pathlib.Path(pidfile)
end = time.time() + 5
while not p.exists() and time.time() < end:
    time.sleep(0.02)
end = time.time() + float(secs)
while wait_for != '-' and not pathlib.Path(wait_for).exists() and time.time() < end:
    time.sleep(0.02)
time.sleep(0.3)  # the sibling's end_run has run by now
pathlib.Path(done).write_text('')
try:
    os.kill(int(p.read_text()), 0)
except OSError:
    sys.exit(9)
'''


def reap(*pids):
    for pid in pids:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def wait_dead(pid, limit=5.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if not testslot.pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


def test_the_end_of_one_group_does_not_kill_its_sibling(monkeypatch, tmp_path):
    """Edge case 2: rs ends first; its end_run must not kill the detached child of vitest,
    which still runs. With one tag for the run it would (vitest exits 9)."""
    script = tmp_path / 'detach.py'
    script.write_text(DETACH)
    a_pid, b_pid = tmp_path / 'a.pid', tmp_path / 'b.pid'
    a_done, b_done = tmp_path / 'a.done', tmp_path / 'b.done'
    long_ = Group('vitest', [sys.executable, '-c', KEEP, str(script), str(b_pid), str(a_done), str(b_done), '10'])
    short = Group('rs', [sys.executable, '-c', KEEP, str(script), str(a_pid), '-', str(a_done), '0'])
    runner(monkeypatch, tmp_path, [long_, short])
    try:
        assert L.run_once(PTW, 7, H) == 0
        st = L.read_state(PTW, H)
        assert st['status'] == 'pass', Path(st['log']).read_text()[-2000:]
        assert sorted(st['group_tags']) == sorted(L.group_tag(st['run_tag'], n) for n in ('vitest', 'rs'))
        assert wait_dead(int(a_pid.read_text())) and wait_dead(int(b_pid.read_text()))
    finally:
        for p in (a_pid, b_pid):
            if p.exists():
                reap(int(p.read_text()))


def test_group_tags_are_distinct_per_group_and_run():
    assert L.group_tag('t1', 'mna') != L.group_tag('t1', 'mna-diagram') != L.group_tag('t2', 'mna')
    assert L.group_tag('t1', 'a b/c').startswith('t1-') and '/' not in L.group_tag('t1', 'a b/c')


def tagged_child(tmp_path, tag):
    script = tmp_path / 'detach.py'
    script.write_text(DETACH)
    pidfile = tmp_path / f'{tag}.pid'
    import subprocess
    subprocess.run([sys.executable, str(script), str(pidfile)], env=dict(os.environ, **{L.RUN_TAG: tag}),
                   check=True)
    end = time.monotonic() + 5
    while not pidfile.exists() and time.monotonic() < end:
        time.sleep(0.02)
    return int(pidfile.read_text())


def test_end_all_ends_the_run_tag_and_every_group_tag(tmp_path):
    """Edge case 3: the run tag (a record before #803) and each group tag are ended."""
    run = new_tag('R1')
    groups = [L.group_tag(run, n) for n in ('vitest', 'mna')]
    pids = [tagged_child(tmp_path, t) for t in (run, *groups)]
    other = tagged_child(tmp_path, L.group_tag(new_tag('R2'), 'vitest'))
    try:
        killed, left = L.end_all({'run_tag': run, 'group_tags': groups})
        assert sorted(killed) == sorted(pids) and left == []
        assert not wait_dead(other, 0.2)
        assert L.end_all(None) == ([], []) and L.end_all({}) == ([], [])
    finally:
        reap(*pids, other)


def test_two_end_all_calls_at_once_leave_each_others_children_alone(tmp_path):
    """tangentswarm #997: two test runs on one host use the same tag name at the same time.
    Each end_all ends only the children of its own run."""
    from concurrent.futures import ThreadPoolExecutor
    import threading
    states, pids = [], []
    try:
        for _ in range(2):
            run = new_tag('R1')
            groups = [L.group_tag(run, n) for n in ('vitest', 'mna')]
            states.append({'run_tag': run, 'group_tags': groups})
            pids.append([])
            for t in (run, *groups):
                pids[-1].append(tagged_child(tmp_path, t))
        idle = tagged_child(tmp_path, new_tag('R1'))  # a third run, which ends nothing
        pids.append([idle])
        both = threading.Barrier(2, timeout=10)

        def end(st):
            both.wait()
            return L.end_all(st)
        with ThreadPoolExecutor(2) as ex:
            ends = list(ex.map(end, states))
        assert [(sorted(killed), left) for killed, left in ends] == [(sorted(p), []) for p in pids[:2]]
        assert not wait_dead(idle, 0.2)
    finally:
        reap(*(p for run in pids for p in run))


R3 = new_tag('R3')
R3_GROUPS = [L.group_tag(R3, n) for n in ('vitest', 'rs')]


def rec(**kw):
    return dict({'repo': PTW, 'pr': 7, 'head': H, 'status': 'running', 'pid': 12345,
                 'started': int(time.time()), 'run_tag': R3, 'group_tags': list(R3_GROUPS)}, **kw)


def test_a_dead_runner_ends_every_group(monkeypatch, tmp_path):
    monkeypatch.setattr(L, '_pid_alive', lambda pid: False)
    pids = [tagged_child(tmp_path, t) for t in R3_GROUPS]
    try:
        L.write_state(PTW, H, rec())
        assert L.verdict(PTW, H)[0] == 'error'
        assert all(wait_dead(p, 0.5) for p in pids)
    finally:
        reap(*pids)


def test_cancel_ends_every_group(monkeypatch, tmp_path):
    monkeypatch.setattr(L, '_pid_alive', lambda pid: False)
    pids = [tagged_child(tmp_path, t) for t in R3_GROUPS]
    try:
        L.write_state(PTW, H, rec())
        assert L.cancel(PTW, H, 'test')['status'] == L.CANCELED
        assert all(wait_dead(p, 0.5) for p in pids)
    finally:
        reap(*pids)


def test_a_timed_out_run_ends_every_group(cfg, monkeypatch, tmp_path):
    cfg('[staging_tests]\ntimeout_minutes = 3\n')
    limit = L.timeout_s()
    monkeypatch.setattr(L, '_pid_alive', lambda pid: True)
    monkeypatch.setattr(os, 'getpgid', lambda pid: (_ for _ in ()).throw(ProcessLookupError()))
    pids = [tagged_child(tmp_path, t) for t in R3_GROUPS]
    try:
        L.write_state(PTW, H, rec(started=1000))
        assert L.verdict(PTW, H, now=1000 + limit + 1)[0] == 'fail'
        assert all(wait_dead(p, 0.5) for p in pids)
    finally:
        reap(*pids)


class Stop(BaseException):
    pass


def test_an_interrupted_runner_ends_its_running_groups(monkeypatch, tmp_path):
    """Edge case 1: the runner is interrupted while a group runs: its processes are ended."""
    script = tmp_path / 'detach.py'
    script.write_text(DETACH)
    pidfile = tmp_path / 'g.pid'
    g = Group('vitest', [sys.executable, '-c', KEEP, str(script), str(pidfile), str(tmp_path / 'never'),
                         str(tmp_path / 'g.done'), '20'])
    runner(monkeypatch, tmp_path, [g])

    class Q:
        def put(self, item):
            pass

        def get(self):
            end = time.monotonic() + 5
            while not pidfile.exists() and time.monotonic() < end:
                time.sleep(0.02)
            raise KeyboardInterrupt
    monkeypatch.setattr(L.queue, 'Queue', Q)
    try:
        with pytest.raises(KeyboardInterrupt):
            L.run_once(PTW, 7, H)
        pid = int(pidfile.read_text())
        assert wait_dead(pid, 1.0)
        assert L.read_state(PTW, H)['status'] == 'error'
    finally:
        if pidfile.exists():
            reap(int(pidfile.read_text()))


# -- the mna session cleanup ------------------------------------------------------------------

def test_clear_sessions_keeps_a_sibling_groups_session(tmp_path):
    """Edge case 4: a session in the test home that carries a running sibling's tag stays; one
    left by an earlier run (no tag of ours) is ended."""
    import subprocess
    target = tmp_path / 'target'
    script = tmp_path / 'detach.py'
    script.write_text(DETACH)
    pids = {}
    sib = L.group_tag(new_tag('R4'), 'mna')
    for name, tag in (('sib', sib), ('old', L.group_tag(new_tag('R0'), 'mna'))):
        tmp = target / f'tmp/home-{name}/sessions/{name}/tmp'
        tmp.mkdir(parents=True)
        pidfile = tmp_path / f'{name}.pid'
        subprocess.run([sys.executable, str(script), str(pidfile)], check=True,
                       env=dict(os.environ, TMPDIR=str(tmp), **{L.RUN_TAG: tag}))
        end = time.monotonic() + 5
        while not pidfile.exists() and time.monotonic() < end:
            time.sleep(0.02)
        pids[name] = int(pidfile.read_text())
    try:
        killed, left = L.clear_sessions(str(target), keep=[sib])
        assert killed == [pids['old']] and left == []
        assert not wait_dead(pids['sib'], 0.2)
    finally:
        reap(*pids.values())


# -- the wait clock of groups at once ---------------------------------------------------------

def events(path, *rows):
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
    return path


def test_overlapping_waits_of_two_groups_count_once(tmp_path):
    a = events(tmp_path / 'a.jsonl', {'ev': 'wait', 'id': 'a', 'pid': 1, 't': 100},
               {'ev': 'acquired', 'id': 'a', 'pid': 1, 't': 110})
    b = events(tmp_path / 'b.jsonl', {'ev': 'wait', 'id': 'b', 'pid': 2, 't': 105},
               {'ev': 'acquired', 'id': 'b', 'pid': 2, 't': 115})
    assert L.slot_wait_s([a, b], 200) == 15  # 100..115, not 10 + 10
    assert L.slot_wait_s([str(a), None, tmp_path / 'missing'], 200) == 10
    st = {'started': 50, 'exec_clock': 1, 'exec_started_at': 90, 'lock_wait_s': 0,
          'slot_events': str(a), 'group_events': [str(b)]}
    assert L.clocks(st, 200) == (15, 200 - 90 - 15)


def test_a_rerun_of_the_head_drops_the_old_group_tags_and_wait_files(monkeypatch, tmp_path):
    """Edge case 3 (stale state): the record of an earlier run of the head names its group tags
    and a wait file with a long wait. The new run keeps none of them."""
    old = events(tmp_path / 'old.jsonl', {'ev': 'wait', 'id': 'o', 'pid': 1, 't': 0},
                 {'ev': 'acquired', 'id': 'o', 'pid': 1, 't': 5000})
    L.write_state(PTW, H, rec(status='error', group_tags=['OLD-vitest'], group_events=[str(old)],
                              group_ends={str(old): 1}, running_groups=['vitest']))
    runner(monkeypatch, tmp_path, [Group('vitest', ['true'])])
    assert L.run_once(PTW, 7, H) == 0
    st = L.read_state(PTW, H)
    assert 'OLD-vitest' not in st['group_tags'] and str(old) not in st['group_events']
    assert str(old) not in st['group_ends']
    assert st['wait_s'] < 5000 and st['running_groups'] == []


def test_without_test_slot_the_group_runs_as_written(monkeypatch, tmp_path):
    out = tmp_path / 'argv'
    g = Group('vitest', [sys.executable, '-c',
                         f'import sys, pathlib; pathlib.Path({str(out)!r}).write_text(" ".join(sys.argv[1:]))',
                         '--maxWorkers=1', '--no-file-parallelism'])
    runner(monkeypatch, tmp_path, [g], slot=False)
    assert L.run_once(PTW, 7, H) == 0
    assert out.read_text().split() == ['--maxWorkers=1', '--no-file-parallelism']


# -- Codex on PR #805: no group command after the runner stops (P1) ---------------------------

def test_a_canceled_group_starts_no_command(tmp_path):
    """The cancel comes before the thread reaches its command: the command never runs."""
    import threading
    mark = tmp_path / 'ran'
    cancel = threading.Event()
    cancel.set()
    res = L._run_group(Group('vitest', ['touch', str(mark)]), ['touch', str(mark)], dict(os.environ),
                       tmp_path, tmp_path / 'out', [], 1, L.group_tag(new_tag('R5'), 'vitest'), cancel)
    assert isinstance(res['exc'], L.GroupCanceled) and not mark.exists()


def test_stop_groups_ends_a_command_started_just_after_the_cancel(tmp_path):
    """Interleaving: the thread passed its cancel check, then the runner stops, then the thread
    starts its command. stop_groups ends it by its tag and joins the thread before it returns."""
    import subprocess
    import threading
    cancel = threading.Event()
    tag = L.group_tag(new_tag('R6'), 'vitest')
    pidfile = tmp_path / 'late.pid'
    code = f"import os, pathlib, time; pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid())); time.sleep(30)"

    def late():
        cancel.wait(5)  # it is past its check when the cancel comes
        subprocess.run([sys.executable, '-c', code], env=dict(os.environ, **{L.RUN_TAG: tag}))
    th = threading.Thread(target=late, daemon=True)
    th.start()
    try:
        assert L.stop_groups([(th, tag)], cancel, limit=10) == []
        assert not th.is_alive()
        assert not pidfile.exists() or wait_dead(int(pidfile.read_text()), 0.5)
    finally:
        if pidfile.exists():
            reap(int(pidfile.read_text()))


def test_an_error_in_the_main_loop_stops_the_group_threads(monkeypatch, tmp_path):
    """Neighbor: not only an interrupt; an error while a group runs (here in the result
    handling of a sibling) also stops and joins the running groups before run_once returns."""
    script = tmp_path / 'detach.py'
    script.write_text(DETACH)
    pidfile = tmp_path / 'g.pid'
    long_ = Group('vitest', [sys.executable, '-c', KEEP, str(script), str(pidfile), str(tmp_path / 'never'),
                             str(tmp_path / 'g.done'), '20'])
    runner(monkeypatch, tmp_path, [long_, Group('rs', ['false'])])
    monkeypatch.setattr(L, 'setup_gap', lambda *a: (_ for _ in ()).throw(RuntimeError('boom')))
    try:
        assert L.run_once(PTW, 7, H) == 1
        assert 'RuntimeError: boom' in L.read_state(PTW, H)['error']
        assert [t for t in __import__('threading').enumerate() if t.name == 'localtests-vitest'] == []
        if pidfile.exists():
            assert wait_dead(int(pidfile.read_text()), 1.0)
    finally:
        if pidfile.exists():
            reap(int(pidfile.read_text()))


# -- Codex on PR #805: a sibling's wait does not hide execution (P2) --------------------------

def clock_rec(tmp_path, ends=None, **files):
    paths = {}
    for name, rows in files.items():
        paths[name] = str(events(tmp_path / f'{name}.jsonl', *rows))
    st = {'started': 0, 'exec_clock': 1, 'exec_started_at': 0, 'lock_wait_s': 0,
          'group_events': list(paths.values()),
          'group_ends': {paths[k]: v for k, v in (ends or {}).items()}}
    return st


def test_execution_counts_while_a_sibling_waits(tmp_path, monkeypatch):
    """vitest executes from 10 on; rs waits from 20 to now: all of it is execution."""
    monkeypatch.setattr(L, '_pid_alive', lambda pid: True)
    st = clock_rec(tmp_path,
                   vitest=[{'ev': 'wait', 'id': 'v', 'pid': 1, 't': 0}, {'ev': 'acquired', 'id': 'v', 'pid': 1, 't': 10}],
                   rs=[{'ev': 'wait', 'id': 'r', 'pid': 2, 't': 20}])
    assert L.clocks(st, 1920) == (10, 1910)


def test_a_wait_after_the_sibling_ended_counts_as_wait(tmp_path, monkeypatch):
    """Neighbor: vitest ran 10..500 (group_ends); rs waited 400..900: 500..900 is idle wait."""
    monkeypatch.setattr(L, '_pid_alive', lambda pid: True)
    st = clock_rec(tmp_path, ends={'vitest': 500},
                   vitest=[{'ev': 'wait', 'id': 'v', 'pid': 1, 't': 0}, {'ev': 'acquired', 'id': 'v', 'pid': 1, 't': 10}],
                   rs=[{'ev': 'wait', 'id': 'r', 'pid': 2, 't': 400}, {'ev': 'acquired', 'id': 'r', 'pid': 2, 't': 900}])
    assert L.clocks(st, 1000) == (10 + 400, 1000 - 410)


def test_two_groups_that_wait_at_once_count_as_wait(tmp_path, monkeypatch):
    """Neighbor: nothing executes while both wait: the shared wait counts once, as wait."""
    monkeypatch.setattr(L, '_pid_alive', lambda pid: True)
    st = clock_rec(tmp_path,
                   vitest=[{'ev': 'wait', 'id': 'v', 'pid': 1, 't': 0}],
                   rs=[{'ev': 'wait', 'id': 'r', 'pid': 2, 't': 50}])
    assert L.clocks(st, 100) == (100, 0)


def test_a_retry_wait_of_the_group_itself_counts_as_wait(tmp_path, monkeypatch):
    """Codex on PR #805: vitest got its slot at 10, its retry waits from 20 on, and no sibling
    runs: 20..2000 is wait, not execution."""
    monkeypatch.setattr(L, '_pid_alive', lambda pid: True)
    st = clock_rec(tmp_path,
                   vitest=[{'ev': 'wait', 'id': 'v', 'pid': 1, 't': 0}, {'ev': 'acquired', 'id': 'v', 'pid': 1, 't': 10},
                           {'ev': 'wait', 'id': 'v2', 'pid': 3, 't': 20}])
    assert L.clocks(st, 2000) == (10 + 1980, 10)


def test_a_retry_wait_while_a_sibling_runs_counts_as_execution(tmp_path, monkeypatch):
    """Neighbor: the retry of vitest waits 20..1000 while rs executes 15..1000: execution."""
    monkeypatch.setattr(L, '_pid_alive', lambda pid: True)
    st = clock_rec(tmp_path,
                   vitest=[{'ev': 'wait', 'id': 'v', 'pid': 1, 't': 0}, {'ev': 'acquired', 'id': 'v', 'pid': 1, 't': 10},
                           {'ev': 'wait', 'id': 'v2', 'pid': 3, 't': 20}],
                   rs=[{'ev': 'wait', 'id': 'r', 'pid': 2, 't': 5}, {'ev': 'acquired', 'id': 'r', 'pid': 2, 't': 15}])
    assert L.clocks(st, 1000) == (10, 990)


def test_the_retry_executes_again_after_its_acquire(tmp_path, monkeypatch):
    """Neighbor: the retry got its slot at 500: 500..now is execution again."""
    monkeypatch.setattr(L, '_pid_alive', lambda pid: True)
    st = clock_rec(tmp_path,
                   vitest=[{'ev': 'wait', 'id': 'v', 'pid': 1, 't': 0}, {'ev': 'acquired', 'id': 'v', 'pid': 1, 't': 10},
                           {'ev': 'wait', 'id': 'v2', 'pid': 3, 't': 20}, {'ev': 'acquired', 'id': 'v2', 'pid': 3, 't': 500}])
    assert L.clocks(st, 1000) == (10 + 480, 10 + 500)
