"""State matrix of tangentswarm #735 (matrix rule #243): a head whose local Staging tests hit
the time limit (localtests.timeout_s) falls back to GitHub Actions, for that head only.

Axes:
  - the local run record of the head: a timeout written by this version (timed_out flag), a
    legacy timeout (error text only, written before #735), a running record past the limit
    (verdict() turns it into a timeout now), a running record of the #737 clock whose test
    execution or whose wait for runner.lock and test slots is past its limit, a real failure ('vitest exited 1'), a runner
    setup error (#712), and a pass;
  - the GitHub Actions run of the head: none, in flight, green, red;
  - the place: the Staging place tests step (stagingplace.Place.step_tests), the Staging gate
    (step_gate: hr-gate row 5) and the Ready merge CI check (readymerge.ReadyMerge.ci_problem);
  - the repo's mode: local by the override and local by config.toml (in github mode the local
    record is never read: test_staging_tests_mode_matrix covers that);
  - the board: Project 4 (tangentcode/platform, staged) and Project 6 (tangentcode/tangentswarm,
    no staging: the Ready merge reads its required checks only and never the local record).
Columns empty, partly full or full do not reach this code: the tests step and the gate run for
the one PR in the place, and the Ready merge for one PR. The human-review label does not reach it.
"""
import itertools
import time

import pytest

from tangentswarm import board, config, localtests as L, readymerge as R, stagingplace as S

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'
H = '9abcdef0' * 5
WF = 'web.yml'

MODES = ('local-override', 'local-config')
RECORDS = ('timeout', 'timeout-legacy', 'running-overdue', 'exec-overdue', 'wait-overdue',
           'fail', 'error', 'pass')
TIMEOUTS = ('timeout', 'timeout-legacy', 'running-overdue', 'exec-overdue', 'wait-overdue')
GH = ('none', 'inflight', 'green', 'red')

PLACE_MATRIX = list(itertools.product(MODES, RECORDS, GH))
READY_MATRIX = list(itertools.product(MODES, RECORDS, GH, (PTW, TS)))


@pytest.fixture(autouse=True)
def one_workflow(monkeypatch):
    monkeypatch.setattr(S, 'TESTS', (WF,))


def set_mode(mode, repo, tmp_path, monkeypatch):
    script = L.checkout(repo) / L.RUNNER_SCRIPT
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text('# fake\n')
    if mode == 'local-override':
        L.set_override(repo, 'local')
    else:
        p = tmp_path / 'config.toml'
        p.write_text(config.EXAMPLE.read_text().replace(
            '[staging_tests]\n', f'[staging_tests]\nmode = {{ "{repo}" = "local" }}\n', 1))
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
        config._cache.pop(p, None)
    assert L.is_local(repo)


def set_record(record, repo):
    now = int(time.time())
    st = {'repo': repo, 'pr': 7, 'head': H, 'status': 'fail', 'started': now - 60, 'finished': now,
          'pid': None, 'groups': [{'name': 'vitest', 'status': 'pass'}]}
    if record == 'timeout':
        st.update(timed_out=True, error=f'{L.TIMEOUT_ERROR} after {L.timeout_s() // 60} min')
    elif record == 'timeout-legacy':  # platform#1109 at e666498a: no flag, only the text
        st.update(error='local tests timed out after 30 min')
    elif record == 'running-overdue':
        st.update(status='running', started=now - L.timeout_s() - 10)
        st.pop('finished')
    elif record == 'exec-overdue':  # tangentswarm #737: execution past timeout_s()
        st.update(status='running', exec_clock=1, started=now - L.timeout_s() - 100,
                  exec_started_at=now - L.timeout_s() - 10, lock_wait_s=90)
        st.pop('finished')
    elif record == 'wait-overdue':  # tangentswarm #737: still waiting for runner.lock past the cap
        st.update(status='running', exec_clock=1, started=now - L.wait_timeout_s() - 10)
        st.pop('finished')
    elif record == 'fail':
        st.update(error='vitest exited 1', failed_group='vitest')
    elif record == 'error':
        st.update(status='error', error='runner setup error: no module numpy')
    else:
        st.update(status='pass')
    L.write_state(repo, H, st)


def gh_run(gh):
    return {'none': None,
            'inflight': {'status': 'in_progress', 'name': WF},
            'green': {'status': 'completed', 'conclusion': 'success', 'name': WF},
            'red': {'status': 'completed', 'conclusion': 'failure', 'name': WF, 'id': 9}}[gh]


class Starts:
    def __init__(self):
        self.calls = []

    def __call__(self, repo, n, head, branch=''):
        self.calls.append((repo, n, head, branch))


@pytest.mark.parametrize('mode,record,gh', PLACE_MATRIX)
def test_staging_place_tests_step(tmp_path, monkeypatch, mode, record, gh):
    set_mode(mode, PTW, tmp_path, monkeypatch)
    set_record(record, PTW)
    starts = Starts()
    monkeypatch.setattr(L, 'start', starts)
    dispatched = []
    g = {'place_runs': lambda repo, head, wfs: {WF: gh_run(gh)},
         'place_dispatch': lambda repo, branch, wfs: dispatched.append((repo, branch, list(wfs))) or [],
         'place_job': lambda repo, run: 'linux', 'place_log': lambda repo, run: 'boom'}
    logs = []
    place = S.Place(g, None, out=logs.append, now=lambda: 1000, repo=PTW)
    monkeypatch.setattr(place, 'applying', lambda n, head: [WF])
    rec = {'step': 'tests'}
    res = place.step_tests({'number': 7, 'head': H, 'branch': 'feat'}, rec)

    if record in TIMEOUTS:
        # the local run is never started again for this head; GitHub Actions decide
        assert starts.calls == [] and any('timed out' in x and 'GitHub Actions' in x for x in logs)
        assert L.verdict(PTW, H)[0] == 'fail' and L.is_timeout(L.verdict(PTW, H)[1])
        if gh == 'none':
            assert res == 'hold' and dispatched == [(PTW, 'feat', [WF])] and rec['dispatched'] == {WF: 1000}
        elif gh == 'inflight':
            assert res == 'hold' and dispatched == []
        elif gh == 'green':
            assert res == 'next' and rec['step'] == 'deploy' and dispatched == []
        else:
            assert res[0] == 'fail' and 'ended failure' in res[1] and res[3] == 'boom'
        return
    # the scope guard: no other record falls back, and GitHub is never read or started
    assert dispatched == [] and 'dispatched' not in rec
    if record == 'fail':
        assert res[0] == 'fail' and 'vitest exited 1' in res[1]
    elif record == 'error':
        assert res == 'hold' and starts.calls == [(PTW, 7, H, 'feat')]
    else:
        assert res == 'next' and rec['step'] == 'deploy'


@pytest.mark.parametrize('mode,record,gh', PLACE_MATRIX)
def test_staging_place_tests_step_after_the_fallback_dispatch(tmp_path, monkeypatch, mode, record, gh):
    """A later pass of the place: the GitHub run is dispatched, so GitHub decides, whatever the
    local record says now (stale-state class: a local record that changes after the dispatch)."""
    set_mode(mode, PTW, tmp_path, monkeypatch)
    set_record(record, PTW)
    starts = Starts()
    monkeypatch.setattr(L, 'start', starts)
    g = {'place_runs': lambda repo, head, wfs: {WF: gh_run(gh)},
         'place_dispatch': lambda repo, branch, wfs: [],
         'place_job': lambda repo, run: '', 'place_log': lambda repo, run: ''}
    place = S.Place(g, None, out=lambda x: None, now=lambda: 1000, repo=PTW)
    monkeypatch.setattr(place, 'applying', lambda n, head: [WF])
    rec = {'step': 'tests', 'dispatched': {WF: 990}}
    res = place.step_tests({'number': 7, 'head': H, 'branch': 'feat'}, rec)
    assert starts.calls == []
    if gh == 'green':
        assert res == 'next'
    elif gh == 'red':
        assert res[0] == 'fail'
    else:
        assert res == 'hold'


@pytest.mark.parametrize('record,row5', list(itertools.product(RECORDS, (True, False))))
def test_staging_gate_row5_after_a_local_timeout(monkeypatch, record, row5):
    """step_gate: after a local timeout, hr-gate row 5 is the GitHub Actions result as it is.
    A green run passes the gate; a row 5 that is not green is never made green by the local
    record. Only a local pass changes row 5."""
    from test_stagingplace import F, G, GREEN, card, place
    L.set_override(PTW, 'local')
    script = L.checkout(PTW) / L.RUNNER_SCRIPT
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text('# fake\n')
    set_record(record, PTW)
    rows = [r if not r[0].startswith('5 ') else (r[0], row5, 'green' if row5 else
            'no Linux GitHub checks on this exact head') for r in GREEN]
    a = card(5, head=H)
    S.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'gate', 'started': 1, 'gate_at': 1}})
    g, f, out = G(rows=rows), F(), []
    g['fetch'] = lambda n, refresh=False: {'number': n, 'headRefOid': H, 'files': {'nodes': []}}
    moved = place(g, f, out).run({board.STAGING: [a]})
    if row5 or record == 'pass':
        assert moved == [(5, board.READY)] and f.failed == []
    else:
        assert (5, board.READY) not in moved


@pytest.mark.parametrize('mode,record,gh,repo', READY_MATRIX)
def test_ready_merge_ci_check(tmp_path, monkeypatch, mode, record, gh, repo):
    set_mode(mode, repo, tmp_path, monkeypatch)
    set_record(record, repo)
    starts = Starts()
    monkeypatch.setattr(L, 'start', starts)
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
        assert why is None and starts.calls == [] and reads == [] and dispatched == []
        return
    if record in TIMEOUTS:
        assert starts.calls == [] and reads == [[WF]]
        assert any('timed out' in x and 'GitHub Actions' in x for x in m.notes)
        if gh == 'green':
            assert why is None and m.red == []
        elif gh == 'red':
            assert 'Linux tests did not pass' in why and not m.wait and m.red == [run]
        elif gh == 'none':
            assert 'has no run' in why and m.wait and dispatched == [[WF]]
        else:
            assert 'still runs' in why and m.wait and dispatched == []
        return
    # the scope guard: a real failure is rework, a setup error waits, a pass merges
    assert dispatched == []
    if record == 'fail':
        assert 'Local Linux tests failed' in why and 'vitest exited 1' in why and not m.wait
        assert [r['local']['status'] for r in m.red] == ['fail']
    elif record == 'error':
        assert 'wait for the runner' in why and m.wait and m.red == []
    else:
        assert why is None


@pytest.mark.parametrize('st,want', [
    (None, False),
    ({'status': 'fail', 'timed_out': True, 'error': 'x'}, True),
    ({'status': 'fail', 'error': 'local tests timed out after 30 min'}, True),  # legacy record
    ({'status': 'fail', 'error': 'vitest exited 1'}, False),
    ({'status': 'fail', 'error': 'mna exited 101'}, False),
    ({'status': 'fail', 'error': 'local test runner (pid 4) exited unexpectedly'}, False),
    ({'status': 'error', 'error': 'local tests timed out after 30 min'}, False),
    ({'status': 'running', 'timed_out': True}, False),
    ({'status': 'pass', 'timed_out': True}, False),
])
def test_is_timeout(st, want):
    assert L.is_timeout(st) is want


def test_a_new_timeout_record_carries_the_flag(monkeypatch):
    now = int(time.time())
    L.write_state(PTW, H, {'repo': PTW, 'pr': 7, 'head': H, 'status': 'running', 'pid': None,
                           'started': now - L.timeout_s() - 1})
    kind, st = L.verdict(PTW, H)
    assert kind == 'fail' and st['timed_out'] is True and st['error'].startswith(L.TIMEOUT_ERROR)
    assert L.read_state(PTW, H)['timed_out'] is True  # written, not only returned


def test_the_fallback_is_per_head():
    """A timeout on one head does not send another head of the same repo, or the same head
    in another repo, to GitHub Actions (keys by repo and head)."""
    set_record('timeout', PTW)
    other = '0fedcba9' * 5
    assert L.is_timeout(L.verdict(PTW, H)[1])
    assert L.verdict(PTW, other) == ('missing', None)
    assert L.verdict(TS, H) == ('missing', None)


def test_a_failed_fallback_dispatch_holds_and_the_next_pass_tries_again(tmp_path, monkeypatch):
    """Failure path: the GitHub dispatch fails. Nothing records it as started, the place holds,
    and the next pass falls back again and dispatches."""
    set_mode('local-override', PTW, tmp_path, monkeypatch)
    set_record('timeout-legacy', PTW)
    monkeypatch.setattr(L, 'start', Starts())
    errs = [['HTTP 500']]
    dispatched = []
    g = {'place_runs': lambda repo, head, wfs: {WF: None},
         'place_dispatch': lambda repo, branch, wfs: errs.pop() if errs else dispatched.append(list(wfs)) or []}
    place = S.Place(g, None, out=lambda x: None, now=lambda: 1000, repo=PTW)
    monkeypatch.setattr(place, 'applying', lambda n, head: [WF])
    rec = {'step': 'tests'}
    p = {'number': 7, 'head': H, 'branch': 'feat'}
    assert place.step_tests(p, rec) == 'hold' and 'dispatched' not in rec and dispatched == []
    assert place.step_tests(p, rec) == 'hold' and rec['dispatched'] == {WF: 1000} and dispatched == [[WF]]
