"""State matrix of tangentswarm #752 (matrix rule #243): a local Staging test runner that died,
was interrupted or did not start is a runner error ('error', as #712), not a test failure. The
Merging place and the Ready merge hold the PR and start the run again after setup_retry_s();
nobody sends the PR back.

Axes:
  - the local run record of the head: a running record whose runner pid is dead (verdict()
    turns it into 'error' now), the 'fail' records of a runner death written before #752
    (exited unexpectedly, was interrupted, did not start), and the controls: a real failure
    ('vitest exited 1') and a pass;
  - the age of a runner-death record: fresh (inside setup_retry_s(): no new run yet) and old
    (past it: start() runs the head again);
  - the GitHub Actions run of the head: none and red (the local record decides; GitHub is
    never read or started for a runner error);
  - the place: the Merging place tests step (stagingplace.Place.step_tests) and the Ready
    merge CI check (readymerge.ReadyMerge.ci_problem);
  - the repo's mode: local by the override and local by config.toml (in github mode the local
    record is never read: test_staging_tests_mode_matrix covers that);
  - the board: Project 4 (tangentcode/platform, staged) and Project 6 (tangentcode/tangentswarm,
    no staging: the Ready merge reads its required checks only and never the local record).
Columns empty, partly full or full do not reach this code: the tests step and the Ready merge
run for one PR. The human-review label does not reach it. No feature flag is read here.
"""
import time

import pytest

from tangentswarm import board, localtests as L, readymerge as R, stagingplace as S
from pairwise import each, pairs
from test_local_timeout_matrix import gh_run, set_mode

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'
H = '7abcdef0' * 5
WF = 'web.yml'

MODES = ('local-override', 'local-config')
GONE = ('dead-pid', 'legacy-exited', 'legacy-interrupted', 'legacy-no-start')
RECORDS = GONE + ('fail', 'pass')
AGES = ('fresh', 'old')
GH = ('none', 'red')

PLACE_MATRIX = pairs(MODES, RECORDS, AGES, GH)
READY_MATRIX = ([(*cell, PTW) for cell in PLACE_MATRIX]
                + each(MODES, RECORDS, AGES, GH, [TS]))  # Project 6 reads no axis


@pytest.fixture(autouse=True)
def one_workflow(monkeypatch):
    monkeypatch.setattr(S, 'TESTS', (WF,))


class Spawn:
    """L.start's spawn: records each runner it would start."""
    def __init__(self):
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        return type('P', (), {'pid': 4343})()


@pytest.fixture
def spawn(monkeypatch):
    sp = Spawn()
    real = L.start
    monkeypatch.setattr(L, 'start', lambda repo, n, head, branch='': real(repo, n, head, branch, spawn=sp))
    return sp


def set_record(record, age, repo, monkeypatch):
    now = int(time.time())
    finished = now - 5 if age == 'fresh' else now - L.setup_retry_s() - 5
    st = {'repo': repo, 'pr': 7, 'head': H, 'status': 'fail', 'started': finished - 60,
          'finished': finished, 'pid': None, 'groups': [{'name': 'vitest', 'status': 'pass'}]}
    alive = {4343}  # the pid of a runner that start() spawns in these tests
    if record == 'dead-pid':  # fresh: verdict() writes finished=now; old: the record is stale
        st.update(status='running', pid=4242)
        st.pop('finished')
        if age == 'old':
            st['started'] = now - L.setup_retry_s() - 65
    elif record == 'legacy-exited':  # platform#1148 at 0a9acc88
        st.update(error='local test runner (pid 4242) exited unexpectedly', pid=4242)
    elif record == 'legacy-interrupted':
        st.update(error='local test runner was interrupted')
    elif record == 'legacy-no-start':
        st.update(error='local test runner did not start: OSError: no python')
    elif record == 'fail':
        st.update(error='vitest exited 1', failed_group='vitest')
    else:
        st.update(status='pass')
    monkeypatch.setattr(L, '_pid_alive', lambda pid: pid in alive)
    L.write_state(repo, H, st)


def rerun_expected(record, age):
    """A dead runner is started again only past setup_retry_s(). A dead pid found now is fresh
    whatever its start time: verdict() records it as finished now."""
    return record in GONE and age == 'old' and record != 'dead-pid'


@pytest.mark.parametrize('mode,record,age,gh', PLACE_MATRIX)
def test_staging_place_tests_step(tmp_path, monkeypatch, spawn, mode, record, age, gh):
    set_mode(mode, PTW, tmp_path, monkeypatch)
    set_record(record, age, PTW, monkeypatch)
    dispatched = []
    g = {'place_runs': lambda repo, head, wfs: {WF: gh_run(gh)},
         'place_dispatch': lambda repo, branch, wfs: dispatched.append((repo, branch, list(wfs))) or [],
         'place_job': lambda repo, run: 'linux', 'place_log': lambda repo, run: 'boom'}
    logs = []
    place = S.Place(g, None, out=logs.append, now=lambda: 1000, repo=PTW)
    monkeypatch.setattr(place, 'applying', lambda n, head: [WF])
    rec = {'step': 'tests'}
    res = place.step_tests({'number': 7, 'head': H, 'branch': 'feat'}, rec)

    assert dispatched == [] and 'dispatched' not in rec  # no GitHub fallback for any record
    if record in GONE:
        assert res == 'hold' and rec['step'] == 'tests'  # held, never sent back
        assert any('runner error' in x and "not the PR's fault" in x for x in logs)
        st = L.read_state(PTW, H)
        if rerun_expected(record, age):
            assert len(spawn.calls) == 1 and st['status'] == 'running' and st['pid'] == 4343
        else:
            assert spawn.calls == [] and st['status'] in ('error', 'fail')
            assert L.verdict(PTW, H)[0] == 'error'
    elif record == 'fail':
        assert res[0] == 'fail' and 'vitest exited 1' in res[1] and spawn.calls == []
    else:
        assert res == 'next' and rec['step'] == 'deploy' and spawn.calls == []


@pytest.mark.parametrize('mode,record,age,gh,repo', READY_MATRIX)
def test_ready_merge_ci_check(tmp_path, monkeypatch, spawn, mode, record, age, gh, repo):
    set_mode(mode, repo, tmp_path, monkeypatch)
    set_record(record, age, repo, monkeypatch)
    from tangentswarm import p6merge
    monkeypatch.setattr(p6merge, 'ci_problem', lambda pr, head: None)
    monkeypatch.setattr(p6merge, 'failed_checks', lambda pr, head: [])
    run = gh_run(gh)
    reads, dispatched = [], []
    m = R.ReadyMerge(repo, 7, runs=lambda head, r, wfs: reads.append(wfs) or ([run] if run else []),
                     doc=lambda *a: None)
    monkeypatch.setattr(m, 'dispatch', lambda pr, head, wfs: dispatched.append(list(wfs)))
    monkeypatch.setattr(m, 'applying', lambda pr, head: [WF])
    m.b = board.for_repo(repo)
    pr = {'number': 7, 'headRefOid': H, 'headRefName': 'feat', 'files': {}}
    why = m.ci_problem(pr)

    if repo == TS:  # Project 6: required checks only; the local record is never read
        assert why is None and spawn.calls == [] and reads == [] and dispatched == []
        return
    assert reads == [] and dispatched == []
    if record in GONE:
        assert 'wait for the runner' in why and m.wait and m.red == []  # a wait, no rework
        assert len(spawn.calls) == (1 if rerun_expected(record, age) else 0)
    elif record == 'fail':
        assert 'Local Linux tests failed' in why and not m.wait and m.red and spawn.calls == []
    else:
        assert why is None and spawn.calls == []


def test_two_places_start_one_rerun(monkeypatch, spawn):
    """Edge cases 2 and 4: the Merging step and the Ready merge both see an old runner-death
    record in one pass. The first start() runs the head again; the second finds it running."""
    set_record('legacy-exited', 'old', PTW, monkeypatch)
    assert L.verdict(PTW, H)[0] == 'error'
    L.start(PTW, 7, H, 'feat')
    L.start(PTW, 7, H, 'feat')
    assert len(spawn.calls) == 1 and L.verdict(PTW, H)[0] == 'running'
