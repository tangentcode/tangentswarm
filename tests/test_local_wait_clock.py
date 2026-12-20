"""tangentswarm #737: the local Staging test timeout counts test execution, not the time a run
waits for runner.lock or a test slot. test-slot reports its wait and acquire times in
$TEST_SLOT_STATE_FILE; a separate cap (wait_timeout_s) stops a run that waits too long.

Edge cases (AGENTS.md self-check):
  1 failure and rollback: an unwritable events file does not stop test-slot
    (test_an_unwritable_state_file_does_not_stop_the_job); a runner that fails still records
    wait_s and exec_s and gives back os.environ (test_a_failed_runner_records_both_clocks_and_restores_env)
  2 stale or out-of-order: verdict() reads the events file at check time
    (test_verdict_reads_an_ongoing_slot_wait_now); a re-run of a head drops the clocks of the
    older run (test_a_rerun_starts_fresh_clocks)
  3 legacy state: a record without exec_clock keeps the old wall-clock rule
    (test_a_legacy_record_keeps_the_wall_clock)
  4 concurrent callers: a wait while another job holds the slot is reported as it happens
    (test_slot_reports_wait_while_another_job_holds_the_slot); duplicate and partial lines
    count once or not at all (test_slot_wait_s_*)
"""
import fcntl
import json
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tangentswarm import config, localtests as L, testslot

PTW = 'tangentcode/platform'
H = 'feedface' * 5


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    def write(text):
        p = tmp_path / f'config-{len(list(tmp_path.glob("config-*.toml")))}.toml'
        p.write_text(text)
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
        config._cache.pop(p, None)
        return p
    return write


@pytest.fixture
def fallback(monkeypatch):
    monkeypatch.setenv('TEST_SLOT_NO_SCOPE', '1')
    monkeypatch.setenv('TEST_SLOTS', '1')
    monkeypatch.delenv('TMUX_PANE', raising=False)
    return testslot.slot_dir()


def events(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines()]


# ---------------------------------------------------------------- test-slot reports

def test_slot_reports_wait_and_acquired(fallback, tmp_path, monkeypatch):
    f = tmp_path / 'ev.jsonl'
    monkeypatch.setenv(testslot.STATE_FILE_ENV, str(f))
    assert testslot.main(['true'], run=lambda *a: (0, False, False)) == 0
    [w, a] = events(f)
    assert (w['ev'], a['ev']) == ('wait', 'acquired')
    assert w['id'] == a['id'] and w['pid'] == a['pid'] == os.getpid() and a['t'] >= w['t']


def test_slot_writes_nothing_without_the_env(fallback, tmp_path, monkeypatch):
    monkeypatch.delenv(testslot.STATE_FILE_ENV, raising=False)
    cwd = tmp_path / 'cwd'
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    assert testslot.main(['true'], run=lambda *a: (0, False, False)) == 0
    assert list(cwd.iterdir()) == []
    assert sorted(p.name for p in fallback.iterdir()) == ['leases.lock', 'slot-0.lock']


def test_an_unwritable_state_file_does_not_stop_the_job(fallback, tmp_path, monkeypatch):
    monkeypatch.setenv(testslot.STATE_FILE_ENV, str(tmp_path / 'no-dir' / 'ev.jsonl'))
    assert testslot.main(['true'], run=lambda *a: (0, False, False)) == 0
    assert testslot.held_slots(fallback) == set()


def test_slot_reports_wait_while_another_job_holds_the_slot(fallback, tmp_path, monkeypatch):
    """Interleaving: while another job holds slot 0, the file has the wait and no acquire."""
    f = tmp_path / 'ev.jsonl'
    monkeypatch.setenv(testslot.STATE_FILE_ENV, str(f))
    fallback.mkdir(parents=True, exist_ok=True)
    holder = open(fallback / 'slot-0.lock', 'a')
    fcntl.flock(holder, fcntl.LOCK_EX)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault('rc', testslot.main(
        ['true'], run=lambda *a: (0, False, False))))
    t.start()
    try:
        end = time.monotonic() + 10
        while not f.exists() and time.monotonic() < end:
            time.sleep(0.02)
        time.sleep(0.3)
        assert [e['ev'] for e in events(f)] == ['wait']
        assert L.slot_wait_s(f, time.time()) >= 0.2  # an ongoing wait counts up to now
    finally:
        fcntl.flock(holder, fcntl.LOCK_UN)
        holder.close()
        t.join(timeout=20)
    assert out['rc'] == 0 and [e['ev'] for e in events(f)] == ['wait', 'acquired']
    w, a = events(f)
    assert L.slot_wait_s(f, time.time() + 1000) == pytest.approx(a['t'] - w['t'])


# ---------------------------------------------------------------- slot_wait_s

def line(ev, key, t, pid=1):
    return json.dumps({'ev': ev, 'id': key, 'pid': pid, 't': t}) + '\n'


def test_slot_wait_s_sums_finished_and_ongoing_waits(tmp_path, monkeypatch):
    monkeypatch.setattr(L, '_pid_alive', lambda pid: pid == 2)
    f = tmp_path / 'ev.jsonl'
    f.write_text(line('wait', 'a', 100) + line('acquired', 'a', 130)  # 30 s, done
                 + line('wait', 'b', 200, pid=2)                     # ongoing: alive
                 + line('wait', 'c', 210, pid=3))                    # dead, never got it
    assert L.slot_wait_s(f, 250) == 30 + 50


def test_slot_wait_s_counts_a_duplicate_once_and_skips_bad_lines(tmp_path):
    f = tmp_path / 'ev.jsonl'
    f.write_text(line('wait', 'a', 100) + line('wait', 'a', 100) + line('acquired', 'a', 110)
                 + line('acquired', 'a', 110) + 'not json\n' + '[1]\n' + '{"ev": "wait", "id": "x"}\n'
                 + '{"ev": "wait", "id": "p", "t": 1')  # a partial last line
    assert L.slot_wait_s(f, 500) == 10
    assert L.slot_wait_s(tmp_path / 'missing', 500) == 0 and L.slot_wait_s(None, 500) == 0


# ---------------------------------------------------------------- verdict()

def running(**kw):
    return dict({'repo': PTW, 'pr': 7, 'head': H, 'status': 'running', 'pid': 4242,
                 'groups': [], 'exec_clock': 1}, **kw)


@pytest.fixture
def alive(monkeypatch):
    monkeypatch.setattr(L, '_pid_alive', lambda pid: True)
    monkeypatch.setattr(os, 'getpgid', lambda pid: (_ for _ in ()).throw(ProcessLookupError()))


def test_a_run_waiting_for_the_runner_lock_does_not_time_out(cfg, alive):
    cfg('[staging_tests]\ntimeout_minutes = 3\nwait_timeout_minutes = 20\n')
    limit, cap = L.timeout_s(), L.wait_timeout_s()
    L.write_state(PTW, H, running(started=1000))
    assert L.verdict(PTW, H, now=1000 + limit + 60)[0] == 'running'
    assert L.verdict(PTW, H, now=1000 + cap)[0] == 'running'
    kind, st = L.verdict(PTW, H, now=1000 + cap + 1)
    assert kind == 'fail' and st['wait_timed_out'] is True and L.is_timeout(st)
    assert st['error'] == f'{L.WAIT_TIMEOUT_ERROR} after {cap // 60} min'
    assert L.read_state(PTW, H)['wait_timed_out'] is True  # written, not only returned


def test_verdict_reads_an_ongoing_slot_wait_now(cfg, alive, tmp_path):
    cfg('[staging_tests]\ntimeout_minutes = 3\nwait_timeout_minutes = 20\n')
    limit, cap = L.timeout_s(), L.wait_timeout_s()
    f = tmp_path / 'ev.jsonl'
    f.write_text(line('wait', 'g1', 1100))  # the first group waits in test-slot from 1100
    L.write_state(PTW, H, running(started=1000, exec_started_at=1050, lock_wait_s=50,
                                  slot_events=str(f)))
    # 50 s of setup before the wait: wall time past the limit is not execution
    assert L.verdict(PTW, H, now=1100 + limit)[0] == 'running'
    with open(f, 'a') as fp:  # the slot is acquired: execution counts again
        fp.write(line('acquired', 'g1', 1100 + limit))
    assert L.verdict(PTW, H, now=1100 + limit + limit - 50)[0] == 'running'
    kind, st = L.verdict(PTW, H, now=1100 + limit + limit - 49)
    assert kind == 'fail' and st['wait_timed_out'] is False and L.is_timeout(st)
    assert st['error'] == f'{L.TIMEOUT_ERROR} after {limit // 60} min of test execution'
    assert st['wait_s'] == 50 + limit and st['exec_s'] == pytest.approx(limit + 1)


def test_slot_waits_count_toward_the_wait_cap(cfg, alive, tmp_path):
    cfg('[staging_tests]\ntimeout_minutes = 3\nwait_timeout_minutes = 20\n')
    cap = L.wait_timeout_s()
    f = tmp_path / 'ev.jsonl'
    f.write_text(line('wait', 'g1', 1000))
    L.write_state(PTW, H, running(started=990, exec_started_at=1000, lock_wait_s=10, slot_events=str(f)))
    assert L.verdict(PTW, H, now=1000 + cap - 10)[0] == 'running'
    kind, st = L.verdict(PTW, H, now=1000 + cap - 9)
    assert kind == 'fail' and st['wait_timed_out'] is True


def test_a_legacy_record_keeps_the_wall_clock(cfg, alive):
    cfg('[staging_tests]\ntimeout_minutes = 3\nwait_timeout_minutes = 20\n')
    limit = L.timeout_s()
    L.write_state(PTW, H, {'repo': PTW, 'pr': 7, 'head': H, 'status': 'running', 'pid': 4242,
                           'started': 1000, 'current_group': 'waiting for runner lock'})
    assert L.verdict(PTW, H, now=1000 + limit)[0] == 'running'
    kind, st = L.verdict(PTW, H, now=1000 + limit + 1)
    assert kind == 'fail' and L.is_timeout(st) and not st['wait_timed_out']


def test_start_marks_the_new_clock(monkeypatch):
    st = L.start(PTW, 7, H, spawn=lambda cmd, **kw: SimpleNamespace(pid=os.getpid()))
    assert st['exec_clock'] == 1


# ---------------------------------------------------------------- the runner

class Group:
    def __init__(self, name, argv):
        self.name, self.argv, self.cwd, self.env = name, argv, '.', {}

    def shell(self):
        return ' '.join(self.argv)


FAKE_SLOT = """#!{py}
import json, os, sys, time, uuid
p = os.environ.get('TEST_SLOT_STATE_FILE')
key = uuid.uuid4().hex
def ev(e):
    if p:
        with open(p, 'a') as f:
            f.write(json.dumps({{'ev': e, 'id': key, 'pid': os.getpid(), 't': time.time()}}) + '\\n')
ev('wait')
time.sleep({wait})
ev('acquired')
os.execvp(sys.argv[1], sys.argv[1:])
"""


def fake_runner(monkeypatch, tmp_path, groups, wait=0.4, prepare=None):
    slot = tmp_path / 'test-slot'
    slot.write_text(FAKE_SLOT.format(py=sys.executable, wait=wait))
    slot.chmod(0o755)
    monkeypatch.setattr(L, 'TEST_SLOT', slot)
    monkeypatch.delenv(L.SLOT_STATE_ENV, raising=False)
    wt = tmp_path / 'wt'
    wt.mkdir(exist_ok=True)
    mod = SimpleNamespace(changed=lambda base, w: ['web/x.ts'], plan=lambda paths, w: (groups, []))
    monkeypatch.setattr(L, '_prepare_worktree', prepare or (lambda repo, head, branch, log: wt))
    monkeypatch.setattr(L, 'merge_main', lambda w, log: 'f' * 40)  # tangentswarm #795: no real git here
    monkeypatch.setattr(L, '_load_affected_tests', lambda w: mod)
    monkeypatch.setattr(L, '_wake_cascade', lambda repo, pr, status: None)
    monkeypatch.setattr(L, '_load_mem_snapshot', lambda: ('0 0 0', 'mem'))


def test_the_runner_records_wait_apart_from_execution(monkeypatch, tmp_path):
    seen = {}

    def prepare(repo, head, branch, log):
        seen['env'] = os.environ.get(L.SLOT_STATE_ENV)  # npm ci and pip run test-slot with it
        return tmp_path / 'wt'

    fake_runner(monkeypatch, tmp_path, [Group('vitest', [sys.executable, '-c', 'import time; time.sleep(0.2)'])],
                prepare=prepare)
    assert L.run_once(PTW, 7, H) == 0
    st = L.read_state(PTW, H)
    assert seen['env'] == st['slot_events'] and Path(st['slot_events']).exists()
    [g] = st['groups']
    assert g['wait_s'] >= 0.3 and g['exec_s'] >= 0.1
    assert g['duration_s'] == pytest.approx(g['wait_s'] + g['exec_s'], abs=0.15)
    assert st['wait_s'] >= g['wait_s'] and st['exec_s'] >= g['exec_s']
    assert st['exec_s'] < st['duration_s']
    assert st['exec_clock'] == 1 and 'lock_wait_s' in st and 'exec_started_at' in st
    log = Path(st['log']).read_text()
    assert f"wait={g['wait_s']}s exec={g['exec_s']}s" in log and 'runner.lock wait=' in log
    assert f"wait={st['wait_s']}s exec={st['exec_s']}s" in log
    assert L.SLOT_STATE_ENV not in os.environ  # given back


def test_a_failed_runner_records_both_clocks_and_restores_env(monkeypatch, tmp_path):
    def boom(repo, head, branch, log):
        raise RuntimeError('no worktree')

    fake_runner(monkeypatch, tmp_path, [], prepare=boom)
    monkeypatch.setenv(L.SLOT_STATE_ENV, '/outer/value')
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'fail' and 'wait_s' in st and 'exec_s' in st
    assert os.environ[L.SLOT_STATE_ENV] == '/outer/value'


def test_a_rerun_starts_fresh_clocks(monkeypatch, tmp_path):
    """A record of an older run of the head (for example a setup error) carries no old clock."""
    fake_runner(monkeypatch, tmp_path, [Group('vitest', ['true'])], wait=0)
    old = tmp_path / 'old.slot.jsonl'
    old.write_text(line('wait', 'z', 1))  # an older run's unfinished wait
    L.write_state(PTW, H, running(status='error', started=int(time.time()), exec_started_at=1,
                                  lock_wait_s=9999, wait_s=9999, exec_s=9999, slot_events=str(old)))
    assert L.run_once(PTW, 7, H) == 0
    st = L.read_state(PTW, H)
    assert st['slot_events'] != str(old) and st['lock_wait_s'] < 60 and st['wait_s'] < 60
    assert st['exec_started_at'] > 1
