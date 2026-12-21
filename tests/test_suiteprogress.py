"""tangentswarm #799: the per-suite progress of a local Staging run (tangentswarm.suiteprogress),
its record in the runner (localtests.run_once, localtests.Progress, localtests.cancel), and what
the page reads of it (mergequeue.tests_view and derive, web/server/merge_queue.py read_place).

Edge cases: 1 failure and rollback (a failed group ends the queued suites as 'canceled'; a host
error in a group ends its suite as 'error'; an interrupted runner leaves no suite 'running');
2 stale state (a run record of an earlier entry of the head, or of another head, gives no bars);
3 legacy state (a record of an older runner has no 'suites': no bars, no error); 4 concurrent
callers (two suites that run at once keep their own counts and clocks)."""
import json
import sys
import threading
import time

import pytest

from tangentswarm import advance as A
from tangentswarm import localtests as L
from tangentswarm import mergequeue as MQ
from tangentswarm import stagingplace as S
from tangentswarm import suiteprogress as P
from tangentswarm import config

H = 'a' * 40
H2 = 'b' * 40
PTW = 'tangentcode/platform'


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """Write a config.toml for one test: cfg('[staging_tests]\\n...')."""
    def write(text):
        p = tmp_path / f'config-{len(list(tmp_path.glob("config-*.toml")))}.toml'
        p.write_text(text)
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
        config._cache.pop(p, None)
        return p
    return write


def counted(text, chunk=7):
    """The counts of text fed in small pieces (a live tail splits lines anywhere)."""
    c = P.Counter()
    for i in range(0, len(text), chunk):
        c.feed(text[i:i + chunk])
    e = P.entry('x', P.RUNNING)
    c.apply(e)
    return e


# ---------------------------------------------------------------- counts from the output

VITEST = """
 \x1b[32m\u2713\x1b[39m web/a.test.ts (12 tests) 30ms
 \u2713 web/b.test.ts (1 test) 3ms
 \u276f web/c.test.ts (5 tests | 2 failed) 50ms
   \u00d7 c does a thing 3ms
"""
VITEST_END = """
 Test Files  1 failed | 2 passed (3)
      Tests  2 failed | 16 passed (18)
"""


def test_vitest_counts_tests_per_file_and_takes_the_total_from_the_summary():
    e = counted(VITEST)
    assert (e['completed'], e['total'], e['failed'], e['phase']) == (18, None, 2, 'running')
    e = counted(VITEST + VITEST_END)
    assert (e['completed'], e['total'], e['failed']) == (18, 18, 2)


CARGO = """   Compiling mna v0.1.0 (/x/tools/mna)
    Finished `test` profile [unoptimized] target(s) in 40.1s
     Running unittests src/lib.rs (target/debug/deps/mna-1)

running 3 tests
test a::one ... ok
test a::two ... FAILED
"""


def test_cargo_counts_each_test_and_the_total_of_running_n_tests():
    e = counted(CARGO.split('\n')[0] + '\n')
    assert e['phase'] == 'compiling' and e['completed'] == 0 and e['total'] is None
    e = counted(CARGO)
    assert (e['completed'], e['total'], e['failed'], e['phase']) == (2, 3, 1, 'running')
    e = counted(CARGO + 'test a::three ... ignored\n\nrunning 2 tests\ntest b::x ... ok\n')
    assert (e['completed'], e['total'], e['failed']) == (4, 5, 1)   # the second binary adds to the total


UNITTEST = """test_a (svc.rs.test_x.T.test_a) ... ok
test_b (svc.rs.test_x.T.test_b)
Says what b does. ... FAIL
test_c (svc.rs.test_x.T.test_c) ... skipped 'no network'
test_d (svc.rs.test_x.T.test_d) ... ERROR
"""


def test_unittest_verbose_counts_each_result_line_and_takes_the_total_from_ran():
    e = counted(UNITTEST)
    assert (e['completed'], e['total'], e['failed']) == (4, None, 2)
    e = counted(UNITTEST + '\n------\nRan 4 tests in 0.2s\n\nFAILED (failures=1, errors=1)\n')
    assert (e['completed'], e['total'], e['failed']) == (4, 4, 2)


def test_a_line_is_counted_once_it_ends_and_a_retry_after_a_runner_line_is_not_counted():
    c = P.Counter()
    c.feed('test a ... o')
    e = P.entry('x', P.RUNNING)
    assert c.apply(e) is False and e['completed'] == 0
    c.feed('k\n--- [vitest] retrying failed files once: [x] ---\n \u2713 web/c.test.ts (5 tests) 1ms\n')
    assert c.apply(e) is True and e['completed'] == 1


# ---------------------------------------------------------------- the plan and the end

def test_the_plan_lists_every_suite_with_the_selected_queued_and_the_rest_skipped_with_why():
    got = P.plan(['vitest', 'rs', 'mna', 'extra'], ['rs', 'vitest'], ('vitest', 'rs', 'mna'))
    assert [(s['name'], s['status'], s.get('why')) for s in got] == [
        ('vitest', 'queued', None), ('rs', 'queued', None),
        ('mna', 'skipped', P.NOT_AFFECTED), ('extra', 'skipped', P.NOT_CONFIGURED)]
    # no configured list: every suite the script knows, the unselected ones not affected
    got = P.plan(['api', 'rs'], ['rs', 'new'], None)
    assert [(s['name'], s['status']) for s in got] == [('api', 'skipped'), ('rs', 'queued'), ('new', 'queued')]


def test_close_ends_the_running_suite_and_cancels_the_queued_ones():
    s = P.plan(['a', 'b', 'c', 'd'], ['a', 'b', 'c'], None)
    P.start(s[0], 100)
    P.end(s[0], P.PASSED, 110)
    P.start(s[1], 110)
    P.close(s, P.ERROR, 130)
    assert [x['status'] for x in s] == ['passed', 'error', 'canceled', 'skipped']
    assert (s[0]['elapsed_s'], s[1]['elapsed_s'], s[1]['finished']) == (10, 20, 130)
    assert P.summary(s) == {'done': 3, 'total': 3, 'failed': 1, 'running': []}
    assert P.summary([]) is None and P.summary(None) is None


# ---------------------------------------------------------------- the runner records it

class Group:
    def __init__(self, name, argv, cwd='.'):
        self.name, self.argv, self.cwd, self.env = name, argv, cwd, {}

    def shell(self):
        return ' '.join(self.argv)


def runner(monkeypatch, tmp_path, groups, table=None, parallel=1):
    """parallel: the groups at once (#803). These tests describe the one-by-one runs, so 1;
    test_two_groups_at_once_each_count_their_own_suite runs 2."""
    from types import SimpleNamespace
    monkeypatch.setattr(L, 'parallel_groups', lambda: parallel)
    monkeypatch.setattr(L, 'mem_available', lambda: L.parallel_mem_floor() + (1 << 30))
    wt = tmp_path / 'wt'
    wt.mkdir(exist_ok=True)
    mod = SimpleNamespace(changed=lambda base, w: ['x'], plan=lambda paths, w: (groups, []))
    if table is not None:
        mod.suites = lambda py: dict.fromkeys(table, ())
    monkeypatch.setattr(L, '_prepare_worktree', lambda repo, head, branch, log: wt)
    monkeypatch.setattr(L, '_load_affected_tests', lambda w: mod)
    monkeypatch.setattr(L, '_wake_cascade', lambda *a: None)


def py(code):
    return [sys.executable, '-c', code]


def statuses(st):
    return [(s['name'], s['status']) for s in st['suites']]


def test_a_sequential_run_records_each_configured_suite(monkeypatch, tmp_path, cfg):
    cfg('[staging_tests]\nsuites = { "tangentcode/platform" = ["vitest", "rs", "mna", "ci"] }\n')
    out = 'test_a (m.T.test_a) ... ok\\ntest_b (m.T.test_b) ... ok\\nRan 2 tests in 0.1s'
    runner(monkeypatch, tmp_path, [Group('rs', py(f'print("{out}")')), Group('vitest', ['true']),
                                   Group('api', ['true'])])
    assert L.run_once(PTW, 7, H) == 0
    st = L.read_state(PTW, H)
    assert statuses(st) == [('vitest', 'passed'), ('rs', 'passed'), ('mna', 'skipped'), ('ci', 'skipped'),
                            ('api', 'skipped')]
    rs = P.find(st['suites'], 'rs')
    assert (rs['completed'], rs['total'], rs['failed']) == (2, 2, 0)
    assert rs['started'] and rs['finished'] and rs['elapsed_s'] is not None
    assert P.find(st['suites'], 'api')['why'] == P.NOT_CONFIGURED
    assert P.find(st['suites'], 'mna')['why'] == P.NOT_AFFECTED


def test_a_repo_with_no_suites_setting_lists_every_suite_of_its_script(monkeypatch, tmp_path):
    runner(monkeypatch, tmp_path, [Group('b', ['true'])], table=['a', 'b', 'c'])
    assert L.run_once('tangentcode/other', 7, H) == 0
    assert statuses(L.read_state('tangentcode/other', H)) == [('a', 'skipped'), ('b', 'passed'), ('c', 'skipped')]


def test_the_plan_is_saved_before_the_groups_run_and_counts_update_while_a_group_runs(monkeypatch, tmp_path, cfg):
    """The selected and skipped suites are in the record when the first group starts, and the
    counts of a running group reach the record before it ends (the live tail)."""
    cfg('[staging_tests]\nsuites = { "tangentcode/platform" = ["rs", "mna"] }\n')
    monkeypatch.setattr(L, 'PROGRESS_TICK_S', 0.05)
    seen = tmp_path / 'seen.json'
    path = L.state_path(PTW, H)
    code = (
        'import json, sys, time\n'
        'print("test_a (m.T.test_a) ... ok", flush=True)\n'
        f'p = {str(path)!r}\n'
        'for _ in range(200):\n'
        '    d = json.load(open(p))\n'
        '    rs = [s for s in d["suites"] if s["name"] == "rs"][0]\n'
        '    if rs["completed"] == 1: break\n'
        '    time.sleep(0.05)\n'
        f'json.dump(d["suites"], open({str(seen)!r}, "w"))\n')
    runner(monkeypatch, tmp_path, [Group('rs', py(code))])
    assert L.run_once(PTW, 7, H) == 0
    live = {s['name']: s for s in json.loads(seen.read_text())}
    assert live['rs']['status'] == 'running' and live['rs']['completed'] == 1
    assert live['mna']['status'] == 'skipped'


def test_a_failed_group_ends_the_queued_suites_as_canceled(monkeypatch, tmp_path, cfg):
    cfg('[staging_tests]\nsuites = { "tangentcode/platform" = ["rs", "mna", "vitest"] }\n')
    runner(monkeypatch, tmp_path, [Group('rs', py('print("test_x (a.B.test_x) ... FAIL"); raise SystemExit(1)')),
                                   Group('mna', ['true'])])
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert statuses(st) == [('rs', 'failed'), ('mna', 'canceled'), ('vitest', 'skipped')]
    assert P.find(st['suites'], 'rs')['failed'] == 1


def test_a_host_error_in_a_group_ends_its_suite_as_error_not_failed(monkeypatch, tmp_path, cfg):
    cfg('[staging_tests]\nsuites = { "tangentcode/platform" = ["rs", "mna"] }\n')
    runner(monkeypatch, tmp_path, [Group('rs', ['false']), Group('mna', ['true'])])
    monkeypatch.setattr(L, 'setup_gap', lambda *a: ['playwright'])
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'error' and statuses(st) == [('rs', 'error'), ('mna', 'canceled')]


def test_an_interrupted_runner_leaves_no_suite_running(monkeypatch, tmp_path, cfg):
    cfg('[staging_tests]\nsuites = { "tangentcode/platform" = ["rs", "mna"] }\n')
    runner(monkeypatch, tmp_path, [Group('rs', ['true']), Group('mna', ['true'])])
    real = L.subprocess.run

    def run(argv, **kw):
        if argv == ['true'] and kw.get('stdout') is not None and getattr(run, 'n', 0) == 1:
            raise KeyboardInterrupt
        run.n = getattr(run, 'n', 0) + (argv == ['true'])
        return real(argv, **kw)
    monkeypatch.setattr(L.subprocess, 'run', run)
    with pytest.raises(KeyboardInterrupt):
        L.run_once(PTW, 7, H)
    st = L.read_state(PTW, H)
    assert st['status'] == 'error' and statuses(st) == [('rs', 'passed'), ('mna', 'error')]


def test_a_new_run_of_the_head_starts_with_no_suites_of_the_old_run(monkeypatch, tmp_path):
    L.repo_dir(PTW).mkdir(parents=True, exist_ok=True)
    L.write_state(PTW, H, {'repo': PTW, 'head': H, 'status': 'error', 'started': 5,
                           'suites': [P.entry('old', P.FAILED)]})

    def prepare(repo, head, branch, log):
        assert L.read_state(PTW, H)['suites'] == []
        raise RuntimeError('stop here')
    runner(monkeypatch, tmp_path, [])
    monkeypatch.setattr(L, '_prepare_worktree', prepare)
    L.run_once(PTW, 7, H)
    assert L.read_state(PTW, H)['suites'] == []


def test_cancel_ends_the_running_and_queued_suites_as_canceled(monkeypatch):
    monkeypatch.setattr(L, '_pid_alive', lambda pid: False)
    monkeypatch.setattr(L, 'end_run', lambda tag: ([], []))
    s = P.plan(['a', 'b', 'c'], ['a', 'b'], None)
    P.start(s[0], 100)
    L.repo_dir(PTW).mkdir(parents=True, exist_ok=True)
    L.write_state(PTW, H, {'repo': PTW, 'head': H, 'status': 'running', 'started': 100, 'suites': s})
    L.cancel(PTW, H, now=160)
    st = L.read_state(PTW, H)
    assert statuses(st) == [('a', 'canceled'), ('b', 'canceled'), ('c', 'skipped')]
    assert st['suites'][0]['elapsed_s'] == 60


def test_class_4_two_suites_that_run_at_once_keep_their_own_counts_and_clocks(tmp_path):
    """The planned parallel runs: two groups write to their own logs at the same time; each
    Progress updates only its own entry, and one lock serializes the saves."""
    suites = P.plan(['vitest', 'rs'], ['vitest', 'rs'], None)
    lock = threading.Lock()
    saves = []

    def save():
        with lock:
            saves.append(json.dumps(suites))
    logs = {n: tmp_path / f'{n}.log' for n in ('vitest', 'rs')}
    for p in logs.values():
        p.write_text('')
    P.start(suites[0], 100)
    P.start(suites[1], 105)
    lines = {'vitest': ' \u2713 web/a.test.ts (4 tests) 1ms\n', 'rs': 'test_a (m.T.test_a) ... ok\n'}

    def write(n, k):
        with open(logs[n], 'a') as f:
            for _ in range(k):
                f.write(lines[n])
                f.flush()
                time.sleep(0.01)
    with L.Progress(logs['vitest'], 0, suites[0], save, tick=0.02), \
            L.Progress(logs['rs'], 0, suites[1], save, tick=0.02):
        ts = [threading.Thread(target=write, args=('vitest', 5)), threading.Thread(target=write, args=('rs', 3))]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
    P.end(suites[1], P.PASSED, 120)
    assert (suites[0]['completed'], suites[0]['status'], suites[0]['started']) == (20, 'running', 100)
    assert (suites[1]['completed'], suites[1]['status'], suites[1]['elapsed_s']) == (3, 'passed', 15)
    assert saves  # the live counts were saved while the groups ran


def test_a_progress_read_error_never_stops_the_run(tmp_path):
    e = P.entry('rs', P.RUNNING)
    with L.Progress(tmp_path / 'gone.log', 0, e, lambda: None, tick=0.01):
        time.sleep(0.05)
    assert e['completed'] == 0


# ---------------------------------------------------------------- what the page reads

def test_derive_shows_the_suites_done_and_the_time_of_entry():
    s = P.plan(['vitest', 'rs', 'mna'], ['vitest', 'rs'], None)
    P.start(s[0], 100)
    P.end(s[0], P.PASSED, 200)
    P.start(s[1], 200)
    s[1].update(completed=312, total=508)
    cur = {'pr': 9, 'head': H, 'step': 'tests', 'started': 50, 'changed': 190}
    st = MQ.derive({'current': cur}, {'head': H, 'status': 'running', 'suites': s, 'started': 60}, 210)
    assert st['text'] == '#9 tests 1/2 suites' and st['entered'] == 50 and st['since'] == 210
    assert st['suites'] == {'done': 1, 'total': 2, 'failed': 0, 'running': ['rs']}
    assert 'rs running 312/508' in st['note'] and 'mna skipped' in st['note']
    # an older runner's record: no suites, the text as before
    st = MQ.derive({'current': cur}, {'head': H, 'status': 'running', 'started': 60}, 210)
    assert st['text'] == '#9 tests' and st['suites'] is None and st['entered'] == 50
    # a later step: no suite count in the text
    st = MQ.derive({'current': dict(cur, step='deploy')}, {'head': H, 'status': 'pass', 'suites': s}, 210)
    assert st['text'] == '#9 deploy' and st['suites'] is None


def test_read_place_adds_the_suites_of_the_local_run_of_the_head(capsys):
    sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1] / 'web' / 'server'))
    try:
        import merge_queue
    finally:
        sys.path.pop(0)
    s = P.plan(['vitest', 'rs'], ['rs'], None)
    L.repo_dir(A.REPO).mkdir(parents=True, exist_ok=True)
    L.write_state(A.REPO, H, {'repo': A.REPO, 'head': H, 'status': 'running', 'started': 95, 'suites': s})
    S.save({'current': {'pr': 4, 'head': H, 'step': 'tests', 'started': 90, 'changed': 95}, 'waiting': {}})
    assert merge_queue.main(['read']) == 0
    cur = json.loads(capsys.readouterr().out)['places'][0]['current']
    assert cur['started'] == 90 and cur['tests']['on'] == 'local'
    assert [(x['name'], x['status']) for x in cur['tests']['suites']] == [('vitest', 'skipped'), ('rs', 'queued')]
    # no local record: no bars, no error, and no claim that GitHub runs the tests
    S.save({'current': {'pr': 4, 'head': H2, 'step': 'tests', 'started': 90}, 'waiting': {}})
    assert merge_queue.main(['read']) == 0
    assert json.loads(capsys.readouterr().out)['places'][0]['current']['tests'] == {'on': 'none'}
    # the place dispatched the GitHub workflows: the GitHub path
    S.save({'current': {'pr': 4, 'head': H2, 'step': 'tests', 'started': 90, 'dispatched': True}, 'waiting': {}})
    assert merge_queue.main(['read']) == 0
    assert json.loads(capsys.readouterr().out)['places'][0]['current']['tests'] == {'on': 'github'}


# Codex P2 on PR #801: a runner that ends from outside (it died, timed out, or did not start)
# must not leave its suites 'running' or 'queued' in the record. Each path that writes an end
# status for the runner closes the suites.

def _running_record(pid=4242):
    s = P.plan(['a', 'b', 'c'], ['a', 'b'], None)
    P.start(s[0], 100)
    L.repo_dir(PTW).mkdir(parents=True, exist_ok=True)
    L.write_state(PTW, H, {'repo': PTW, 'head': H, 'status': 'running', 'pid': pid, 'started': 100,
                           'exec_started_at': 100, 'exec_clock': 1, 'suites': s})


def test_a_dead_runner_closes_its_suites(monkeypatch):
    monkeypatch.setattr(L, '_pid_alive', lambda pid: False)
    monkeypatch.setattr(L, 'end_run', lambda tag: ([], []))
    _running_record()
    assert L.verdict(PTW, H, now=200)[0] == 'error'
    assert statuses(L.read_state(PTW, H)) == [('a', 'error'), ('b', 'canceled'), ('c', 'skipped')]


def test_a_timed_out_runner_closes_its_suites(monkeypatch):
    monkeypatch.setattr(L, '_pid_alive', lambda pid: False if pid is None else True)
    monkeypatch.setattr(L, 'end_run', lambda tag: ([], []))
    monkeypatch.setattr(L.os, 'killpg', lambda *a: None)
    monkeypatch.setattr(L.os, 'getpgid', lambda pid: pid)
    _running_record()
    now = 100 + L.timeout_s() + 60
    kind, st = L.verdict(PTW, H, now=now)
    assert kind == 'fail' and L.is_timeout(st)
    assert statuses(L.read_state(PTW, H)) == [('a', 'error'), ('b', 'canceled'), ('c', 'skipped')]


def test_the_page_settles_the_suites_of_an_ended_record_that_an_older_runner_left_open():
    s = P.plan(['a', 'b'], ['a', 'b'], None)
    P.start(s[0], 100)
    cur = {'pr': 4, 'head': H, 'step': 'tests', 'started': 90}
    tv = MQ.tests_view(cur, {'head': H, 'status': 'error', 'finished': 150, 'suites': s})
    assert [x['status'] for x in tv['suites']] == ['error', 'canceled']
    assert s[0]['status'] == 'running'   # a copy: the record is not changed by a read
    tv = MQ.tests_view(cur, {'head': H, 'status': 'running', 'suites': s})
    assert [x['status'] for x in tv['suites']] == ['running', 'queued']


def test_two_groups_at_once_each_count_their_own_suite(monkeypatch, tmp_path, cfg):
    """tangentswarm #803: two groups run at once; each suite counts only its own tests (each
    group writes its own output file), both end as passed, and no suite stays running."""
    cfg('[staging_tests]\nsuites = { "tangentcode/platform" = ["rs", "ci"] }\n')
    two = 'test_a (m.T.test_a) ... ok\\ntest_b (m.T.test_b) ... ok\\nRan 2 tests in 0.1s'
    one = 'test_c (m.T.test_c) ... ok\\nRan 1 test in 0.1s'
    runner(monkeypatch, tmp_path, [Group('rs', py(f'import time; time.sleep(0.3); print("{two}")')),
                                   Group('ci', py(f'import time; time.sleep(0.3); print("{one}")'))],
           parallel=2)
    assert L.run_once(PTW, 7, H) == 0
    st = L.read_state(PTW, H)
    assert statuses(st) == [('rs', 'passed'), ('ci', 'passed')]
    by = {s['name']: s for s in st['suites']}
    assert any(g.get('parallel_with') for g in st['groups'])
    assert (by['rs']['completed'], by['ci']['completed']) == (2, 1), by
