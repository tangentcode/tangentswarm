"""State matrix of tangentswarm #755 (matrix rule #243): a PR that enters the Merging place
again on a head whose local test run failed before that entry gets one new run for the entry,
not the old failure again. A run of this entry that fails sends the PR back as before.

Axes:
  - the local run record of the head: a failure that finished before the entry ('stale'),
    a failure that finished after it (the run of this entry: 'fresh'), a timeout before the
    entry (#837: a new local run, as for any failure), a pass, a running run, no record, and a runner
    or host error (#712, #752, #755: held);
  - the place record: written by enter() (it has 'started') and a legacy record with no
    'started' (written before the field existed: no rerun, the old behavior);
  - dry run: on and off;
  - the TESTS flag of the place (stagingplace.TESTS): workflows named and none.
The board: Project 4 (tangentcode/platform, the Merging place). Project 6 (tangentswarm,
methodology) has no Merging place, so this step never runs there. Columns empty, partly full
or full do not reach this code: the tests step runs for the one PR in the place. The
human-review label does not reach it.
"""
import itertools
import os
import time
from types import SimpleNamespace

import pytest

from tangentswarm import localtests as L, stagingplace as S
from pairwise import each, pairs
from test_local_timeout_matrix import set_mode

PTW, MNV = 'tangentcode/platform', 'tangentcode/minavo.app'
H = '5cdae05c' * 5
WF = 'web.yml'
LATE = 15 * 60  # the suite can run this long between the import and the test (#1002)

RECORDS = ('stale-fail', 'fresh-fail', 'stale-timeout', 'pass', 'running', 'missing', 'error')
PLACE_RECS = ('entered', 'legacy')
DRY = (False, True)
# the rerun rule reads three axes: all of them for the records that can be run again
RERUN = ('stale-fail', 'stale-timeout')
STATE_MATRIX = ([(*cell, 'on') for cell in itertools.product(RERUN, PLACE_RECS, DRY)]
                + [(*cell, 'on') for cell in pairs([r for r in RECORDS if r not in RERUN], PLACE_RECS, DRY)]
                + each(RECORDS, PLACE_RECS, DRY, ['off']))  # no tests: the record is never read


class Spawn:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if self.fail:
            raise OSError('no python')
        return SimpleNamespace(pid=os.getpid())


@pytest.fixture(params=[0, LATE], ids=['on-time', 'late'])
def entry(request, monkeypatch):
    """The time the PR entered the place, read when the test runs. A value read at import is too
    old when the test runs late in the suite (#1002): 'late' puts the clock ahead of the import."""
    real = time.time
    monkeypatch.setattr(time, 'time', lambda: real() + request.param)
    return int(time.time()) - 100


@pytest.fixture
def spawn(monkeypatch):
    sp = Spawn()
    real = L.start
    monkeypatch.setattr(L, 'start', lambda *a, **kw: real(*a, **dict(kw, spawn=sp)))
    return sp


def set_record(record, entry, repo=PTW):
    if record == 'missing':
        return
    st = {'repo': repo, 'pr': 7, 'head': H, 'status': 'fail', 'started': entry - 1000,
          'finished': entry - 100, 'error': 'vitest exited 1', 'failed_group': 'vitest',
          'groups': [{'name': 'vitest', 'status': 'fail'}]}
    if record == 'fresh-fail':
        st.update(started=entry + 5, finished=entry + 50)
    elif record == 'stale-timeout':
        st.update(timed_out=True, error=f'{L.TIMEOUT_ERROR} after 30 min of test execution')
    elif record == 'pass':
        st.update(status='pass', error=None, failed_group=None)
    elif record == 'running':
        st.update(status='running', pid=os.getpid(), exec_clock=1, started=int(time.time()))
        st.pop('finished')
    elif record == 'error':
        st.update(status='error', finished=int(time.time()),
                  error='runner host error: vitest exited 1 with every test passed')
    L.write_state(repo, H, st)


def place(entry, dry=False):
    logs = []
    g = {'place_runs': lambda repo, head, wfs: {}, 'place_dispatch': lambda repo, branch, wfs: []}
    pl = S.Place(g, None, dry_run=dry, out=logs.append, now=lambda: entry + 60, repo=PTW)
    pl.applying = lambda n, head: [WF]
    return pl, logs


def place_rec(kind, entry):
    rec = {'pr': 7, 'head': H, 'step': 'tests'}
    if kind == 'entered':  # as Place.enter writes it
        rec['started'] = entry
    return rec


@pytest.mark.parametrize('record,prec,dry,tests', STATE_MATRIX)
def test_staging_tests_step(tmp_path, monkeypatch, entry, spawn, record, prec, dry, tests):
    set_mode('local-override', PTW, tmp_path, monkeypatch)
    monkeypatch.setattr(S, 'TESTS', (WF,) if tests == 'on' else ())
    monkeypatch.setattr(L, 'setup_retry_s', lambda: 600)  # the 'error' record is inside it
    set_record(record, entry)
    pl, logs = place(entry, dry)
    dispatched = []
    pl.g['place_dispatch'] = lambda repo, branch, wfs: dispatched.append(wfs) or []
    rec = place_rec(prec, entry)
    res = pl.step_tests({'number': 7, 'head': H, 'branch': 'feat'}, rec)
    st = L.read_state(PTW, H)

    assert dispatched == [] and 'dispatched' not in rec  # #837: never GitHub Actions
    if tests == 'off':  # no tests: the record is never read
        assert res == 'next' and rec['step'] == 'deploy' and spawn.calls == []
        return
    rerun = record in RERUN and prec == 'entered'
    if rerun and dry:
        assert res == 'hold' and spawn.calls == [] and st['status'] == 'fail'
        assert any('would run the local tests again' in x for x in logs)
    elif rerun:  # the issue's case: a new run for this entry, no send back
        assert res == 'hold' and len(spawn.calls) == 1 and st['status'] == 'running'
        assert rec['local_started'] == entry + 60 and rec['step'] == 'tests'
        assert any('run again' in x for x in logs)
    elif record in ('stale-fail', 'fresh-fail'):  # this entry's own failure, or a legacy record
        assert res[0] == 'fail' and 'vitest exited 1' in res[1] and spawn.calls == []
    elif record == 'stale-timeout':  # a legacy place record: the local failure, no rerun
        assert res[0] == 'fail' and L.TIMEOUT_ERROR in res[1] and spawn.calls == []
    elif record == 'pass':
        assert res == 'next' and rec['step'] == 'deploy' and spawn.calls == []
    elif record == 'missing':
        assert res == 'hold' and len(spawn.calls) == (0 if dry else 1)
    else:  # running, error: held, nothing new
        assert res == 'hold' and spawn.calls == []


def test_a_duplicate_pass_starts_one_rerun(tmp_path, monkeypatch, entry, spawn):
    """Edge cases 2 and 4: the next pass (or a second daemon) after the rerun started finds the
    run going and starts nothing."""
    set_mode('local-override', PTW, tmp_path, monkeypatch)
    set_record('stale-fail', entry)
    pl, _ = place(entry)
    rec = place_rec('entered', entry)
    p = {'number': 7, 'head': H, 'branch': 'feat'}
    assert pl.step_tests_local(p, rec) == 'hold'
    assert pl.step_tests_local(p, rec) == 'hold'
    assert len(spawn.calls) == 1


def test_the_rerun_of_this_entry_that_fails_sends_the_pr_back(tmp_path, monkeypatch, entry, spawn):
    """One rerun per entry: once the new run fails (after the entry), the PR goes back."""
    set_mode('local-override', PTW, tmp_path, monkeypatch)
    set_record('stale-fail', entry)
    pl, _ = place(entry)
    rec = place_rec('entered', entry)
    p = {'number': 7, 'head': H, 'branch': 'feat'}
    assert pl.step_tests_local(p, rec) == 'hold'
    st = L.read_state(PTW, H)
    st.update(status='fail', finished=entry + 900, error='vitest exited 1')
    L.write_state(PTW, H, st)
    res = pl.step_tests_local(p, rec)
    assert res[0] == 'fail' and len(spawn.calls) == 1


# Codex on PR #760: what another caller writes between the place's read and its start(). Each one
# is built from the entry time when the test runs (#1002).
RACES = {
    'fail-after-entry': lambda entry: (
        {'started': entry + 5, 'finished': entry + 50, 'error': 'rs exited 2'}, 'fail'),
    'timeout-after-entry': lambda entry: (
        {'started': entry + 5, 'finished': entry + 50, 'timed_out': True,
         'error': f'{L.TIMEOUT_ERROR} after 30 min of test execution'}, 'fail'),
    'timeout-before-entry': lambda entry: (
        {'timed_out': True, 'error': f'{L.TIMEOUT_ERROR} after 30 min of test execution'}, 'rerun'),
    'pass': lambda entry: (
        {'status': 'pass', 'finished': entry + 50, 'error': None, 'failed_group': None}, 'next'),
    'error': lambda entry: (
        {'status': 'error', 'finished': int(time.time()), 'error': 'runner host error: x'}, 'hold'),
    'legacy-runner-gone': lambda entry: (
        {'finished': entry + 50, 'error': 'local test runner was interrupted'}, 'hold'),
    'running': lambda entry: (
        {'status': 'running', 'pid': os.getpid(), 'exec_clock': 1, 'started': int(time.time()),
         'finished': None}, 'hold'),
}


@pytest.mark.parametrize('race', sorted(RACES))
def test_a_record_written_by_another_caller_before_start_is_read_as_a_first_read(
        tmp_path, monkeypatch, entry, race):
    """Edge case 2 (Codex on PR #760): the place read a stale failure, but before its start()
    another caller wrote a newer record. start() keeps it and starts nothing, and the place
    takes it through the normal branches: a pass goes on, a failure or timeout of this entry
    sends the PR back, an error or a run holds. A timeout from before this entry is stale too:
    start() runs the tests again (#837)."""
    set_mode('local-override', PTW, tmp_path, monkeypatch)
    monkeypatch.setattr(L, 'setup_retry_s', lambda: 600)
    monkeypatch.setattr(L, 'runner_retry_s', lambda: 600)  # #772: the quick retry of a dead runner
    set_record('stale-fail', entry)
    fields, want = RACES[race](entry)
    newer = {k: v for k, v in dict(L.read_state(PTW, H), **fields).items() if v is not None}
    real, sp = L.start, Spawn()

    def racing_start(*a, **kw):
        L.write_state(PTW, H, newer)
        return real(*a, **dict(kw, spawn=sp))
    monkeypatch.setattr(L, 'start', racing_start)
    pl, _ = place(entry)
    rec = place_rec('entered', entry)
    res = pl.step_tests_local({'number': 7, 'head': H, 'branch': 'feat'}, rec)
    assert len(sp.calls) == (1 if want == 'rerun' else 0)
    if want == 'fail':
        assert res[0] == 'fail' and fields['error'] in res[1]
    elif want == 'next':
        assert res == 'next' and rec['step'] == 'deploy'
    else:
        assert res == 'hold' and rec['step'] == 'tests'


def test_a_rerun_that_does_not_start_holds_and_is_not_a_failure(tmp_path, monkeypatch, entry):
    """Edge case 1: the spawn of the rerun fails. The record is a runner error (held, tried
    again after setup_retry_s()), the PR is not sent back with the old log."""
    set_mode('local-override', PTW, tmp_path, monkeypatch)
    set_record('stale-fail', entry)
    real, sp = L.start, Spawn(fail=True)
    monkeypatch.setattr(L, 'start', lambda *a, **kw: real(*a, **dict(kw, spawn=sp)))
    pl, _ = place(entry)
    rec = place_rec('entered', entry)
    p = {'number': 7, 'head': H, 'branch': 'feat'}
    assert pl.step_tests_local(p, rec) == 'hold'
    assert L.verdict(PTW, H)[0] == 'error'
    assert pl.step_tests_local(p, rec) == 'hold'  # held as a runner error, not sent back


def test_the_rerun_is_keyed_by_repo(tmp_path, monkeypatch, entry, spawn):
    """Class 4: a stale failure of the same head in another repo does not start a run here."""
    set_mode('local-override', PTW, tmp_path, monkeypatch)
    set_record('stale-fail', entry, repo=MNV)
    set_record('fresh-fail', entry)
    pl, _ = place(entry)
    res = pl.step_tests_local({'number': 7, 'head': H, 'branch': 'feat'}, place_rec('entered', entry))
    assert res[0] == 'fail' and spawn.calls == []
    assert L.read_state(MNV, H)['status'] == 'fail'
