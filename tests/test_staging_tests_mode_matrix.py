"""State matrix of PR #677 (matrix rule #243): the per-repo switch between local and GitHub
Staging tests, in the two board-flow places that read it.

Axes:
  - the repo's mode: github (default), local by the swarm-staging-tests override, local by
    config.toml, and local asked for but with no scripts/affected-tests (stays github);
  - the local run record of the head: missing, running, pass, fail, error (a runner setup
    error, tangentswarm #712: a hold, never a send-back);
  - a GitHub run already dispatched for this head by the Merging place (in flight) or not;
  - the place: the Merging place tests step (stagingplace.Place.step_tests) and the Ready
    merge CI check (readymerge.ReadyMerge.ci_problem);
  - the board: Project 4 (tangentcode/platform, staged) and Project 6 (tangentcode/tangentswarm,
    no staging: the Ready merge reads its required checks and never the switch).
Columns empty, partly full or full do not reach this code: the tests step runs for the one
PR in the place, and the Ready merge for one PR. The human-review label does not reach it.
"""
import itertools

import pytest

from tangentswarm import board, config, localtests as L, readymerge as R, stagingplace as S

from pairwise import each

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'
H = '12345678' * 5
WF = 'web.yml'
GREEN = {'status': 'completed', 'conclusion': 'success', 'name': WF}

MODES = ('github', 'local-override', 'local-config', 'local-no-runner')
RECORDS = ('missing', 'running', 'pass', 'fail', 'error')

PLACE_MATRIX = ([(*cell, False) for cell in itertools.product(MODES, RECORDS)]
                + each(MODES, RECORDS, [True]))  # a dispatched run: GitHub decides
READY_MATRIX = ([(*cell, PTW) for cell in itertools.product(MODES, RECORDS)]
                + each(MODES, RECORDS, [TS]))  # Project 6 reads no axis


@pytest.fixture(autouse=True)
def one_workflow(monkeypatch):
    monkeypatch.setattr(S, 'TESTS', (WF,))


def set_mode(mode, repo, tmp_path, monkeypatch):
    """Put repo in mode; return the mode the code must see."""
    if mode != 'local-no-runner':
        script = L.checkout(repo) / L.RUNNER_SCRIPT
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text('# fake\n')
    if mode in ('local-override', 'local-no-runner'):
        L.set_override(repo, 'local')
    elif mode == 'local-config':
        p = tmp_path / 'config.toml'
        p.write_text(config.EXAMPLE.read_text().replace(
            '[staging_tests]\n', f'[staging_tests]\nmode = {{ "{repo}" = "local" }}\n', 1))
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
        config._cache.pop(p, None)
    return 'local' if mode in ('local-override', 'local-config') else 'github'


def set_record(record, repo):
    if record == 'missing':
        return
    st = {'repo': repo, 'pr': 7, 'head': H, 'status': record, 'started': 0, 'pid': None,
          'groups': [{'name': 'vitest', 'status': 'pass'}], 'error': {'fail': 'vitest exited 1', 'error': 'runner setup error: no module numpy'}.get(record)}
    if record == 'running':
        import time
        st['started'] = int(time.time())
    L.write_state(repo, H, st)


class Starts:
    def __init__(self):
        self.calls = []

    def __call__(self, repo, n, head, branch=''):
        self.calls.append((repo, n, head, branch))


@pytest.mark.parametrize('mode,record,inflight', PLACE_MATRIX)
def test_staging_place_tests_step(tmp_path, monkeypatch, mode, record, inflight):
    want = set_mode(mode, PTW, tmp_path, monkeypatch)
    set_record(record, PTW)
    starts = Starts()
    monkeypatch.setattr(L, 'start', starts)
    runs = {WF: {'status': 'in_progress', 'name': WF}} if inflight else {WF: None}
    dispatched = []
    g = {'place_runs': lambda repo, head, wfs: dict(runs),
         'place_dispatch': lambda repo, branch, wfs: dispatched.append((repo, branch, list(wfs))) or []}
    logs = []
    place = S.Place(g, None, out=logs.append, now=lambda: 1000, repo=PTW)
    monkeypatch.setattr(place, 'applying', lambda n, head: [WF])
    rec = {'step': 'tests'}
    if inflight:
        rec['dispatched'] = {WF: 990}
    res = place.step_tests({'number': 7, 'head': H, 'branch': 'feat'}, rec)

    if want == 'github' or inflight:
        # GitHub decides: a dispatched run is never cut off by a later switch to local
        assert starts.calls == []
        if inflight:
            assert res == 'hold' and dispatched == []
        else:
            assert res == 'hold' and dispatched == [(PTW, 'feat', [WF])]
        return
    assert dispatched == []
    if record == 'missing':
        assert res == 'hold' and starts.calls == [(PTW, 7, H, 'feat')]
    elif record == 'running':
        assert res == 'hold' and starts.calls == [] and any('still running' in x for x in logs)
    elif record == 'pass':
        assert res == 'next' and rec['step'] == 'deploy' and starts.calls == []
    elif record == 'error':  # tangentswarm #712: the host's fault: hold, ask start() to retry
        assert res == 'hold' and starts.calls == [(PTW, 7, H, 'feat')]
        assert any('setup error' in x and 'no module numpy' in x for x in logs)
    else:
        assert res[0] == 'fail' and 'vitest exited 1' in res[1] and starts.calls == []


@pytest.mark.parametrize('mode,record,repo', READY_MATRIX)
def test_ready_merge_ci_check(tmp_path, monkeypatch, mode, record, repo):
    want = set_mode(mode, repo, tmp_path, monkeypatch)
    set_record(record, repo)
    starts = Starts()
    monkeypatch.setattr(L, 'start', starts)
    from tangentswarm import p6merge
    monkeypatch.setattr(p6merge, 'ci_problem', lambda pr, head: None)
    monkeypatch.setattr(p6merge, 'failed_checks', lambda pr, head: [])
    gh_runs = []
    m = R.ReadyMerge(repo, 7, runs=lambda head, r, wfs: gh_runs.append(wfs) or [], doc=lambda *a: None)
    monkeypatch.setattr(m, 'dispatch', lambda pr, head, wfs: None)
    m.b = board.for_repo(repo)  # run() sets it
    assert m.b.staging == (repo == PTW)
    pr = {'number': 7, 'headRefOid': H, 'headRefName': 'feat', 'files': {}}
    why = m.ci_problem(pr)

    if repo == TS:  # Project 6: required checks only; the switch is never read
        assert why is None and starts.calls == [] and gh_runs == []
        return
    if want == 'github':
        assert starts.calls == [] and gh_runs == [[WF]]
        assert why and 'has no run' in why and m.wait
        return
    if record == 'pass':
        assert why is None and starts.calls == []
    elif record == 'fail':
        assert 'Local Linux tests failed' in why and 'vitest exited 1' in why and starts.calls == []
        # Codex on PR #677: rework, as a red GitHub run is: the plain sweep sends it back
        assert not m.wait and [r['local']['status'] for r in m.red] == ['fail']
    elif record == 'running':
        assert 'still running' in why and m.wait and m.red == [] and starts.calls == []
    elif record == 'error':  # tangentswarm #712: a wait with no rework, and start() may retry
        assert 'wait for the runner' in why and 'no module numpy' in why
        assert m.wait and m.red == [] and starts.calls == [(repo, 7, H, 'feat')]
    else:  # missing: no green GitHub run either, so the local run starts once
        assert 'started' in why and m.wait and starts.calls == [(repo, 7, H, 'feat')]
