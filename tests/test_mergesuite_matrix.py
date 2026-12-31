"""tangentswarm #977: the deploy's test suite passes on the PR head merged onto main before a merge.

State matrix (AGENTS.md, #243): Ready with one PR and with two; Project 6 tangentswarm (the gate)
and the repos with no gate (methodology; the platform, Project 4); each suite state (none,
running, pass, fail, main red, conflict, hung); main that moves before the merge; an unlabeled PR
and a human-review PR with its approval; the plain sweep and a bot's call. No feature flag.
"""
import contextlib
import subprocess
import sys

import pytest

from tangentswarm import board, deploy as D, mergesuite as M, p6merge, readymerge as R, readysweep, readywake, worker_mcp
from test_p6merge import HEAD, World as P6World, full
from test_readysweep_matrix import METH, PTW, TS, World, merge_argv, pr, sweep

H1, H2, MAIN, MAIN2 = '1' * 40, '2' * 40, 'a1' * 20, 'b2' * 20
FAILED = 'x\nFAILED tests/test_localcfg.py::test_no_string - AssertionError\n1 failed, 9 passed'


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    """The gate is on, with a fake main and a fake unit start: box.main, box.units, box.ends."""
    class Box:
        main, units, queued = MAIN, [], []
        pytest_in = None  # the Pythons that have pytest; None: each one
    Box.units, Box.queued, Box.pythons = [], [], []
    monkeypatch.setattr(M, 'applies', M.REAL_APPLIES)
    monkeypatch.setattr(M, 'main_sha', lambda run=None: Box.main)

    def cmd(argv, **kw):
        if argv[1:] == ['-c', 'import pytest']:
            return (0, '') if Box.pytest_in is None or argv[0] in Box.pytest_in else (1, 'No module named pytest')
        assert argv[0] == 'systemd-run', argv
        Box.pythons.append(argv[argv.index('-m') - 1])
        Box.units.append((argv[argv.index('--pr') + 1], argv[argv.index('--head') + 1]))
        return 0, ''
    monkeypatch.setattr(D, 'run_cmd', cmd)
    monkeypatch.setattr(readysweep, 'queue', lambda n, by='': Box.queued.append((n, by)))
    return Box


class Suite:
    """A fake deploy.Deploy for one run: git answers and the suite's result."""
    sleep = staticmethod(lambda s: None)

    def __init__(self, head, res=(True, 'ok', None, False), main=MAIN, conflict=False, fetch=(0, '')):
        self.head, self.res, self.main, self.conflict, self.fetch, self.tested = head, res, main, conflict, fetch, []

    def git(self, *a, timeout=300):
        if a[0] == 'fetch':
            return self.fetch
        if a[0] == 'merge-tree':
            assert a[2:] == (self.main, self.head)
            return (1, 'CONFLICT (content)') if self.conflict else (0, 'e' * 40)
        assert 'commit-tree' in a, a
        return 0, 'c' * 40

    def rev(self, ref):
        return self.main if ref.endswith('/main') else self.head

    def turn(self):  # the serial test lock (tests/test_suiteparts.py)
        return contextlib.nullcontext()

    def tests(self, commit):
        self.tested.append(commit)
        if isinstance(self.res, Exception):
            raise self.res
        return self.res


def finish(n=7, head=H1, **kw):
    return M.run(TS, n, head, d=Suite(head, **kw), sleep=lambda s: None)


def fail(n=7, head=H1, **kw):
    return finish(n, head, res=(False, FAILED, None, False), **kw)


def ready(n=7, head=H1, to=board.READY):
    R.note_staged(TS, n, head, to)
    return pr(n, head=head, repo=TS)


# -- the Ready merge -----------------------------------------------------------------------------

def test_no_result_starts_one_run_and_the_pr_waits_then_a_pass_merges(gate):
    w = World([ready()], repo=TS)
    for _ in range(2):  # the second sweep finds the run and starts no other
        m = w.m(7)
        assert m.run()['state'] == 'refused' and m.wait
    assert gate.units == [('7', H1)] and not w.merges()
    assert finish()['status'] == 'pass'
    assert gate.queued == [(board.for_repo(TS).number, 'merge-suite')]  # the end wakes the sweep
    assert w.m(7).run()['state'] == 'merged' and w.merges() == [merge_argv(7, TS, H1)]


def test_a_failed_suite_never_merges_and_goes_back_with_the_log(gate):
    w = World([ready()], repo=TS)
    w.m(7).run()
    fail()
    res = w.m(7).run()
    assert res['state'] == 'sent-back' and 'test_no_string' in res['why']
    assert w.ex.moves == [(7, 'I7', board.IN_PROGRESS)] and not w.merges()
    assert any('1 failed, 9 passed' in str(c[-1]) for c in w.calls)  # the log is in the comment


@pytest.mark.parametrize('state', ['none', 'fail'])
def test_a_bots_call_does_not_merge_past_the_suite(gate, state):
    w = World([ready()], repo=TS)
    if state == 'fail':
        w.m(7).run()
        fail()
    m = w.m(7)
    m.plain = False
    assert m.run()['state'] == 'refused' and not w.merges()


def test_main_that_moved_makes_the_pass_stale_and_the_suite_runs_again(gate):
    w = World([ready()], repo=TS)
    w.m(7).run()
    finish()
    gate.main = MAIN2
    m = w.m(7)
    assert m.run()['state'] == 'refused' and m.wait and not w.merges()
    assert gate.units == [('7', H1)] * 2


def test_main_that_moves_between_the_check_and_the_merge_stops_the_merge(gate, monkeypatch):
    w = World([ready()], repo=TS)
    w.m(7).run()
    finish()
    seen = iter([MAIN, MAIN2])
    monkeypatch.setattr(M, 'main_sha', lambda run=None: next(seen))
    m = w.m(7)
    res = m.run()
    assert res['state'] == 'refused' and 'main moved' in res['why'] and m.wait and not w.merges()


def while_waiting(monkeypatch, change):
    """change() runs during the read of main under the merge lock (the second read of a run)."""
    calls = []

    def main_sha(run=None):
        calls.append(1)
        if len(calls) == 2:
            change()
        return MAIN
    monkeypatch.setattr(M, 'main_sha', main_sha)


THREAD = {'id': 'T', 'isResolved': False, 'isOutdated': False, 'comments': {'nodes': []}}


@pytest.mark.parametrize('kw, why', [
    (dict(labels={'nodes': [{'name': 'blocked'}]}), 'blocked'),
    (dict(reviewThreads={'pageInfo': {}, 'nodes': [THREAD]}), 'unresolved review thread'),
    (dict(isDraft=True), 'draft'), (dict(headRefOid=H2), 'the head'), (dict(state='CLOSED'), 'closed'),
    (dict(mergeable='CONFLICTING'), 'conflicts'), (None, board.NEEDS_INPUT)])
def test_a_blocker_that_comes_during_the_wait_for_the_lock_stops_the_ready_merge(gate, monkeypatch, kw, why):
    """Codex on PR #980: neither the head nor main moves, so the suite still passes."""
    w = World([ready()], repo=TS)
    w.m(7).run()
    finish()

    def change():
        if kw is None:
            w.ex.cols[7] = board.NEEDS_INPUT
        else:
            w.prs[7] = dict(w.prs[7], **kw)
    while_waiting(monkeypatch, change)
    m = w.m(7)
    res = m.run()
    assert res['state'] == 'refused' and why in res['why'] and m.wait
    assert not w.merges() and w.ex.moves == []


def test_a_new_head_needs_its_own_run(gate):
    w = World([ready()], repo=TS)
    w.m(7).run()
    finish()
    w2 = World([ready(head=H2)], repo=TS)
    assert w2.m(7).run()['state'] == 'refused' and gate.units[-1] == ('7', H2)


def test_two_prs_in_ready_run_one_at_a_time_and_each_on_the_main_with_the_other(gate):
    w = World([ready(7, H1), ready(8, H2)], repo=TS)
    sweep(w)
    assert gate.units == [('7', H1)]  # 8 waits for the run of 7
    finish(7, H1)
    real = w.sh

    def sh(argv):
        if argv[:3] == ['gh', 'pr', 'merge']:
            gate.main = MAIN2
        return real(argv)
    w.sh = sh
    sweep(w)
    assert w.merges() == [merge_argv(7, TS, H1)] and gate.units[-1] == ('8', H2)
    fail(8, H2, main=MAIN2)  # green alone, red with 7 in main: the #927 and #933 case
    sweep(w)
    assert len(w.merges()) == 1 and w.ex.moves == [(8, 'I8', board.IN_PROGRESS)]


def test_a_main_that_is_red_itself_is_no_rework_of_the_pr(gate):
    w = World([ready()], repo=TS)
    w.m(7).run()
    fail()
    D.write_log({'target': MAIN, 'tests': 'fail', 'result': 'not-deployed'})
    m = w.m(7)
    assert m.run()['state'] == 'refused' and m.wait and w.ex.moves == [] and not w.merges()


def test_a_conflict_with_main_waits_and_runs_no_suite(gate):
    w = World([ready()], repo=TS)
    w.m(7).run()
    d = Suite(H1, conflict=True)
    assert M.run(TS, 7, H1, d=d)['status'] == 'conflict' and d.tested == []
    m = w.m(7)
    assert m.run()['state'] == 'refused' and m.wait and not w.merges()


@pytest.mark.parametrize('kw', [
    dict(res=(False, 'timed out', 'tests/test_x.py::test_y', False)),
    dict(res=RuntimeError('boom')), dict(fetch=(1, 'no route')),
    dict(res=(False, 'git worktree add failed: disk', None, False))])
def test_a_run_with_no_result_is_tried_again_then_needs_a_judgment(gate, monkeypatch, kw):
    monkeypatch.setattr(M, 'TRIES', 2)
    w = World([ready()], repo=TS)
    for k in range(M.TRIES):
        m = w.m(7)
        assert m.run()['state'] == 'refused' and m.wait
        assert len(gate.units) == k + 1
        assert finish(**kw)['status'] in M.BROKEN
    m = w.m(7)
    assert m.run()['state'] == 'refused' and not m.wait and not m.red
    assert len(gate.units) == M.TRIES and w.ex.moves == [] and not w.merges()


def test_after_the_retry_time_a_broken_run_starts_once_more(gate, monkeypatch):
    monkeypatch.setattr(M, 'TRIES', 1)
    M.start(TS, 7, H1, MAIN)
    at = finish(res=RuntimeError('boom'))['at']
    begun = []
    look = lambda now: M.problem(TS, 7, H1, begin=lambda *a: begun.append(a), now=now)[0]  # noqa: E731
    assert look(at + M.RETRY - 1) == 'judge' and begun == []
    assert look(at + M.RETRY) == 'judge' and begun == [(TS, 7, H1, MAIN)]


def test_a_run_that_died_does_not_hold_the_gate(gate):
    M.start(TS, 7, H1, MAIN, now=1000.0)
    assert M.running(now=1000.0 + M.START_GRACE - 1) == f'{TS}#7'
    assert M.running(now=1000.0 + M.START_GRACE) is None
    assert M.result(TS, 7, H1, MAIN, now=1000.0 + M.START_GRACE)[0] == 'error'


def test_a_unit_that_does_not_start_is_an_error_and_not_a_run(gate):
    M.start(TS, 7, H1, MAIN, run=lambda argv, timeout=None: (1, 'no bus'))
    assert M.running() is None and M.load()[f'{TS}#7']['status'] == 'error'


# -- the Python of the suite, and a suite that cannot start (#985) ----------------------------------

def test_the_suite_starts_with_a_python_that_has_pytest_whoever_asks(gate, monkeypatch, cfg):
    """2026-12-29, PR #984: the Ready sweep ran as /usr/bin/python3, which has no pytest."""
    cfg('[swarm]\npython = "/venv/bin/python"\n')
    monkeypatch.setattr(sys, 'executable', '/usr/bin/python3')
    gate.pytest_in = {'/venv/bin/python', '/other/python'}
    World([ready()], repo=TS).m(7).run()
    assert gate.pythons == ['/venv/bin/python']
    monkeypatch.setenv('TANGENTSWARM_PYTHON', '/other/python')  # the setting of the bin/ wrappers
    assert D.suite_python() == '/other/python'
    gate.pytest_in = {'/usr/bin/python3'}  # another installation: only the caller's Python has it
    assert D.suite_python() == '/usr/bin/python3'


def test_a_host_with_no_pytest_is_an_error_and_never_sends_the_pr_back(gate, monkeypatch):
    monkeypatch.setattr(M, 'TRIES', 2)
    gate.pytest_in = set()
    w = World([ready()], repo=TS)
    for _ in range(M.TRIES):
        m = w.m(7)
        assert m.run()['state'] == 'refused' and m.wait
        rec = M.load()[f'{TS}#7']
        assert rec['status'] == 'error' and 'pytest' in rec['detail'] and M.running() is None
    m = w.m(7)
    assert m.run()['state'] == 'refused' and not m.wait and not m.red  # a judgment, no rework
    assert gate.units == [] and w.ex.moves == [] and not w.merges()


def test_a_run_by_hand_takes_the_python_with_pytest_or_is_an_error(gate, monkeypatch, cfg):
    cfg('[swarm]\npython = "/venv/bin/python"\n')
    monkeypatch.setattr(sys, 'executable', '/usr/bin/python3')
    monkeypatch.setattr(M, 'merged_commit', lambda d, n, head: ('c' * 40, MAIN, ''))
    used = []
    monkeypatch.setattr(D.Deploy, 'tests', lambda self, commit: used.append(self.python) or (True, '', None, False))
    gate.pytest_in = {'/venv/bin/python'}
    assert M.run(TS, 7, H1)['status'] == 'pass' and used == ['/venv/bin/python']
    gate.pytest_in = set()
    assert M.run(TS, 7, H1)['status'] == 'error' and len(used) == 1


NO_PYTEST = '/usr/bin/python3: No module named pytest'


@pytest.mark.parametrize('res, state', [
    ((1, NO_PYTEST), 'error'),
    ((127, "FileNotFoundError: [Errno 2] No such file or directory: '/gone/python'"), 'error'),
    ((1, f'{NO_PYTEST}\nFAILED tests/test_x.py::test_y\n1 failed'), 'fail'),  # a test printed the line
    ((2, 'ERROR tests/test_x.py - ImportError'), 'fail')])  # the PR breaks the collection
def test_only_a_suite_that_did_not_start_is_a_fault_of_the_host(gate, monkeypatch, tmp_path, res, state):
    """pytest can also go away between the look and the run."""
    monkeypatch.setattr(M, 'merged_commit', lambda d, n, head: ('c' * 40, MAIN, ''))
    d = D.Deploy(H1, 7, live='/live', python='/usr/bin/python3', scratch=tmp_path / 's',
                 run=lambda argv, **kw: res if '-m' in argv else (0, ''))
    M.start(TS, 7, H1, MAIN)
    assert M.run(TS, 7, H1, d=d)['status'] == state


@pytest.mark.parametrize('sig', ['SIGKILL', 'SIGTERM'])
def test_a_suite_that_a_signal_ended_is_no_failure_of_the_pr(gate, monkeypatch, tmp_path, sig):
    """tangentswarm #1013: PR #1016 was sent back with a log of dots only. A real child process."""
    monkeypatch.setattr(M, 'TRIES', 2)
    monkeypatch.setattr(M, 'merged_commit', lambda d, n, head: ('c' * 40, MAIN, ''))
    child = ("import os, signal; print('....', flush=True); "
             f"open(os.environ['{D.CURRENT_ENV}'], 'w').write('tests/test_x.py::test_y\\n'); "
             f"os.kill(os.getpid(), signal.{sig})")

    def run(argv, cwd=None, env=None, timeout=None, watch=None):
        return D.run_watched([sys.executable, '-c', child], env=env, timeout=60, poll=0.1, **watch) if watch else (0, '')
    d = D.Deploy(H1, 7, live='/live', python=sys.executable, scratch=tmp_path / 's', run=run)
    w = World([ready()], repo=TS)
    for _ in range(M.TRIES):
        m = w.m(7)
        assert m.run()['state'] == 'refused' and m.wait
        rec = M.run(TS, 7, H1, d=d)
        assert rec['status'] in M.BROKEN and sig in rec['detail'] and 'tests/test_x.py::test_y' in rec['detail']
    m = w.m(7)
    assert m.run()['state'] == 'refused' and not m.wait and not m.red  # a judgment, no rework
    assert w.ex.moves == [] and not w.merges()


def test_a_second_runner_leaves_the_first_ones_record_alone(gate):
    M.start(TS, 7, H1, MAIN)

    class Nested(Suite):
        def tests(self, commit):
            assert M.running() == f'{TS}#7'
            assert M.run(TS, 8, H2, d=Suite(H2), sleep=lambda s: None) is None
            assert M.start(TS, 8, H2, MAIN).startswith('no suite started')
            return self.res
    assert M.run(TS, 7, H1, d=Nested(H1))['status'] == 'pass'
    assert list(M.load()) == [f'{TS}#7'] and M.running() is None


@pytest.mark.parametrize('newer', [H2, H1])  # a new head, and a new run of the same head
@pytest.mark.parametrize('state', ['queued', 'pass', 'fail', 'error'])
def test_a_late_unit_never_replaces_a_newer_run_in_any_state(gate, state, newer):
    """Codex on PR #980: the unit of the first run starts after START_GRACE, when a newer run
    has the record, also when that run is finished."""
    M.start(TS, 7, H1, MAIN, now=1000.0)
    late = M.load()[f'{TS}#7']['run']
    M.start(TS, 7, newer, MAIN)
    rec = dict(M.load()[f'{TS}#7'], status=state)
    assert rec['run'] != late
    M._save(TS, 7, rec)
    d = Suite(H1)
    assert M.run(TS, 7, H1, d=d, run_id=late) is None
    assert d.tested == [] and M.load()[f'{TS}#7'] == rec and gate.queued == []


def test_the_unit_gets_the_id_of_its_run_and_the_same_unit_runs_once(gate):
    argvs = []
    M.start(TS, 7, H1, MAIN, run=lambda argv, timeout=None: argvs.append(argv) or (0, ''))
    rid = argvs[0][argvs[0].index('--run') + 1]
    assert M.run(TS, 7, H1, d=Suite(H1), run_id=rid)['status'] == 'pass'
    d = Suite(H1)
    assert M.run(TS, 7, H1, d=d, run_id=rid) is None and d.tested == []


def test_a_start_that_times_out_keeps_the_result_of_the_unit_it_started(gate):
    def slow(argv, timeout=None):
        M.run(TS, 7, H1, d=Suite(H1), run_id=argv[argv.index('--run') + 1])
        return 124, 'timed out'
    M.start(TS, 7, H1, MAIN, run=slow)
    assert M.result(TS, 7, H1, MAIN)[0] == 'pass'


def test_a_human_review_pr_merges_only_with_its_approval_and_the_suite(gate):
    p = ready(to=board.HUMAN_REVIEW)
    w = World([p], repo=TS)
    assert w.m(7).run()['state'] == 'refused' and gate.units == []  # no approval: no run is spent
    R.note_approved(TS, 7, H1)
    w.m(7).run()
    assert gate.units == [('7', H1)]
    finish()
    assert w.m(7).run()['state'] == 'merged'


@pytest.mark.parametrize('kw', [dict(labels=('blocked',)), dict(mergeable='UNKNOWN'), dict(threads=('T',))])
def test_a_pr_that_fails_another_check_gets_no_run(gate, kw):
    R.note_staged(TS, 7, H1, board.READY)
    w = World([pr(7, head=H1, repo=TS, **kw)], repo=TS)
    assert w.m(7).run()['state'] == 'refused' and gate.units == []


@pytest.mark.parametrize('repo', [METH, PTW])
def test_a_repo_that_the_deploy_does_not_serve_has_no_suite(gate, repo):
    R.note_staged(repo, 7, H1, board.READY)
    w = World([pr(7, head=H1, repo=repo)], repo=repo)
    assert w.m(7).run()['state'] == 'merged' and gate.units == []


def test_an_unreadable_main_never_merges(gate):
    gate.main = None
    w = World([ready()], repo=TS)
    m = w.m(7)
    assert m.run()['state'] == 'refused' and m.wait and gate.units == [] and not w.merges()


def test_a_dry_run_starts_nothing(gate):
    w = World([ready()], repo=TS)
    w.m(7, dry=True).run()
    assert gate.units == [] and M.load() == {}


# -- the done report and MERGE-READY ----------------------------------------------------------------

@pytest.mark.parametrize('col', [board.IN_PROGRESS, board.AUTO_REVIEW, board.READY])
def test_a_done_report_with_no_result_goes_to_ready_and_does_not_merge(gate, monkeypatch, col):
    moves = []
    monkeypatch.setattr(board, 'move_card', lambda g, item, to, sh=None, **kw: moves.append((
        kw['frm'], to, R.staged_head(TS, 90))))  # the record is there before the move wakes the sweep
    w = P6World([full()])
    w.cols = [col]
    res = w.run()
    assert res.get('waiting') and not res['merged'] and w.merges() == [] and w.posts == []
    assert gate.units == [('90', HEAD)]
    assert moves == ([] if col == board.READY else [(col, board.READY, HEAD)])
    assert bool(readywake.CALLS) == (col != board.READY)


@pytest.mark.parametrize('col', [board.HUMAN_REVIEW, board.NEEDS_INPUT, board.BLOCKED])
def test_a_card_that_a_person_holds_is_not_moved_and_not_merged(gate, monkeypatch, col):
    monkeypatch.setattr(board, 'move_card', lambda *a, **k: pytest.fail('moved'))
    w = P6World([full()])
    w.cols = [col]
    res = w.run()
    assert not res['merged'] and not res.get('waiting') and col in res['why'] and w.merges() == []


def test_a_failed_move_to_ready_is_an_exception_and_not_a_wait(gate, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError('boom')
    monkeypatch.setattr(board, 'move_card', boom)
    w = P6World([full()])
    res = w.run()
    assert not res.get('waiting') and 'not moved to Ready' in res['why'] and len(w.posts) == 1


def test_a_done_report_merges_after_a_pass_and_is_refused_after_a_failure(gate):
    M.start(TS, 90, HEAD, MAIN)
    fail(90, HEAD)
    w = P6World([full()])
    res = w.run()
    assert not res['merged'] and 'test_no_string' in res['why'] and w.merges() == []
    M._save(TS, 90, {'head': HEAD, 'main': MAIN, 'status': 'pass', 'at': 1})
    assert w.run()['merged'] and len(w.merges()) == 1


def passed(n=90):
    M._save(TS, n, {'head': HEAD, 'main': MAIN, 'status': 'pass', 'at': 1})


@pytest.mark.parametrize('kw, why', [
    (dict(labels={'nodes': [{'name': 'blocked'}]}), 'blocked'),
    (dict(reviewThreads={'nodes': [THREAD]}), 'unresolved review thread'),
    (dict(headRefOid=H2), 'the PR head is')])
@pytest.mark.parametrize('suite', ['pass', 'none'])  # the merge itself, and the move to Ready
def test_a_blocker_that_comes_during_the_suite_check_stops_the_done_report(gate, monkeypatch, suite, kw, why):
    monkeypatch.setattr(board, 'move_card', lambda *a, **k: pytest.fail('moved'))
    w = P6World([full()])

    def change():
        w.prs = [dict(w.prs[-1], **kw)]
    if suite == 'pass':
        passed()
        while_waiting(monkeypatch, change)
    else:
        monkeypatch.setattr(M, 'main_sha', lambda run=None: change() or MAIN)
    res = w.run()
    assert not res['merged'] and not res.get('waiting') and why in res['why'] and w.merges() == []


@pytest.mark.parametrize('main', [MAIN, MAIN2])
def test_a_pr_that_the_sweep_merged_during_the_wait_is_cleaned_up_with_no_second_merge(gate, monkeypatch, main):
    w = P6World([full()])
    passed()
    seen = []

    def main_sha(run=None):
        seen.append(1)
        if len(seen) == 1:
            return MAIN
        w.prs = [dict(w.prs[-1], state='MERGED')]
        return main
    monkeypatch.setattr(M, 'main_sha', main_sha)
    assert w.run()['merged'] and w.merges() == [] and w.posts == [] and len(w.removed) == 1


def test_a_pr_merged_before_the_move_to_ready_is_no_exception(gate, monkeypatch):
    monkeypatch.setattr(board, 'move_card', lambda *a, **k: pytest.fail('moved'))
    w = P6World([full()])

    def main_sha(run=None):
        w.prs = [dict(w.prs[-1], state='MERGED')]
        return MAIN
    monkeypatch.setattr(M, 'main_sha', main_sha)
    assert w.run().get('waiting') and w.posts == []


def test_a_merge_event_of_a_merged_pr_never_asks_for_the_suite(gate):
    w = P6World([full(state='MERGED')])
    assert w.run(trigger='merged')['merged'] and gate.units == []


def test_the_worker_is_told_to_end_its_turn(monkeypatch):
    from tangentswarm import stophook
    monkeypatch.setattr(stophook, 'pushed_head', lambda wt: ('b', HEAD))
    monkeypatch.setattr(worker_mcp, 'p6_pr_of', lambda *a: (90, HEAD, 'b'))
    out = worker_mcp.p6_done('/w', TS, merge=lambda *a, **k: {'merged': False, 'waiting': True, 'why': 'suite'})
    assert out['waiting'] and not out['done'] and 'End your turn' in out['next']


# -- the tree that is tested: real git, a local origin ----------------------------------------------

def test_the_tested_commit_is_the_head_merged_onto_the_main_of_now(tmp_path):
    def git(cwd, *a):
        r = subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', *a], cwd=cwd,
                           capture_output=True, text=True, check=True)
        return r.stdout.strip()
    src, live = tmp_path / 'src', tmp_path / 'live'
    src.mkdir()
    git(src, 'init', '-q', '-b', 'main')

    def commit(name, text):
        (src / name).write_text(text)
        git(src, 'add', '.')
        git(src, 'commit', '-qm', name)
        return git(src, 'rev-parse', 'HEAD')
    commit('a', '1\n')
    git(tmp_path, 'clone', '-q', str(src), str(live))
    git(src, 'checkout', '-qb', 'feat')
    head = commit('b', 'pr\n')
    git(src, 'update-ref', 'refs/pull/7/head', head)
    git(src, 'checkout', '-q', 'main')
    main = commit('c', 'other pr\n')
    before = git(live, 'rev-parse', 'HEAD')

    def run(argv, cwd=None, env=None, timeout=None, watch=None):
        r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
        return r.returncode, (r.stdout + r.stderr).strip()
    d = D.Deploy(head, 7, live=str(live), run=run, sleep=lambda s: None)
    made, on, _ = M.merged_commit(d, 7, head)
    assert on == main
    assert git(live, 'ls-tree', '--name-only', made).split() == ['a', 'b', 'c']
    assert git(live, 'rev-list', '--parents', '-n1', made).split()[1:] == [main, head]
    assert git(live, 'rev-parse', 'HEAD') == before and git(live, 'status', '--porcelain') == ''
    assert not (live / '.git' / 'FETCH_HEAD').exists()  # a deploy that runs now reads its own fetch
    with pytest.raises(RuntimeError, match='the PR head is'):
        M.merged_commit(d, 7, main)  # the PR moved on: no result for the old head
    clash = commit('b', 'main\n')
    assert M.merged_commit(d, 7, head)[:2] == (None, clash)


def test_the_run_uses_the_deploys_own_test_command(gate, monkeypatch, tmp_path):
    """The suite of the gate and of the deploy is one function: a change of the deploy's command,
    knobs or environment is a change of the gate too."""
    seen = []
    monkeypatch.setattr(D.Deploy, 'tests', lambda self, commit: seen.append((commit, self.scratch.name)) or
                        (True, '', None, False))
    monkeypatch.setattr(M, 'merged_commit', lambda d, n, head: ('c' * 40, MAIN, ''))
    assert M.run(TS, 7, H1)['status'] == 'pass' and seen == [('c' * 40, 'merge-suite-test')]
