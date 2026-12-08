"""The state matrix of the failed-run alert (tangentswarm #322, the #243 rule: watchdog.py
changed). One row per reachable cell. No network."""
import pytest

from tangentswarm import boardcache
from tangentswarm import runalerts as RA
from tangentswarm import watchdog as WD

REPO = 'tangentcode/tangentswarm'
PATH = '.github/workflows/deploy.yml'
LIVE = {'paths': {PATH}, 'deleted': set()}
GONE = {'paths': set(), 'deleted': set()}


def run(rid, conclusion='failure', at='2026-12-07T16:00:00Z', attempt=1, branch='main'):
    return {'id': rid, 'run_attempt': attempt, 'workflow_id': 7, 'path': PATH, 'name': 'Deploy',
            'head_branch': branch, 'status': 'completed', 'conclusion': conclusion, 'created_at': at,
            'html_url': f'https://github.com/{REPO}/actions/runs/{rid}'}


LATER_OK = run(2, 'success', at='2026-12-07T17:00:00Z')
RERUN_OK = run(1, 'success', attempt=2)
OTHER_BRANCH_OK = run(3, 'success', at='2026-12-07T17:00:00Z', branch='other')


# cell: (the run's conclusion, already alerted, workflow live, a success seen) -> outcome
@pytest.mark.parametrize('cell, conclusion, alerted, live, success, outcome', [
    ('new failure', 'failure', False, LIVE, None, 'new'),
    ('new timed_out', 'timed_out', False, LIVE, None, 'new'),
    ('new startup_failure', 'startup_failure', False, LIVE, None, 'new'),
    ('new failure, workflows unknown', 'failure', False, None, None, 'new'),
    ('alerted failure, seen again', 'failure', True, LIVE, None, 'suppressed'),
    ('gone workflow, never alerted', 'failure', False, GONE, None, 'gone'),
    ('gone workflow, alerted', 'failure', True, GONE, None, 'suppressed'),
    ('failure, later success', 'failure', False, LIVE, LATER_OK, 'resolved'),
    ('failure, successful re-run', 'failure', False, LIVE, RERUN_OK, 'resolved'),
    ('failure, success on another branch', 'failure', False, LIVE, OTHER_BRANCH_OK, 'new'),
    ('alerted failure, later success', 'failure', True, LIVE, LATER_OK, 'resolved'),
    ('success', 'success', False, LIVE, None, 'nothing'),
    ('cancelled', 'cancelled', False, LIVE, None, 'nothing'),
])
def test_run_check_matrix(cell, conclusion, alerted, live, success, outcome):
    sent = []

    def send(text, key):
        sent.append(text)
        return True, 'sent (test)'
    if alerted:
        RA.check(REPO, runs=[run(1)], live=LIVE, send=send)
        sent.clear()
    if success is not None:
        RA.check(REPO, runs=[success], live=live, send=send)
    res = RA.check(REPO, runs=[run(1, conclusion)], live=live, read_live_too=False, send=send)
    got = ('new' if res['new'] else 'gone' if res['gone'] else
           'resolved' if not RA.open_failures(REPO) and alerted and success else
           'resolved' if res['resolved'] else 'suppressed' if res['suppressed'] else 'nothing')
    assert got == outcome, cell
    assert len(sent) == (1 if outcome in ('new', 'gone') else 0), cell


# cell: (dry run, seconds since the last runs pass) -> the pass runs
@pytest.mark.parametrize('cell, dry, since, ran', [
    ('first pass', False, None, True),
    ('due', False, WD.RUNS_EVERY, True),
    ('not due yet', False, WD.RUNS_EVERY - 1, False),
    ('dry run, due', True, WD.RUNS_EVERY, False),
])
def test_watchdog_runs_pass_matrix(monkeypatch, cell, dry, since, ran):
    calls = []
    monkeypatch.setattr(boardcache, 'snapshot', lambda gql, age: {})
    w = WD.Watchdog(g={'gql': None}, runs=lambda: calls.append(1) or [], out=lambda line: None, dry=dry)
    for name in ('pane_pass', 'needs_input_pass', 'promote_pass', 'hung_pass', 'codex_pass', 'sweep_pass',
                 'sanity_tick', 'sitting_tick', 'autosit_tick'):
        monkeypatch.setattr(w, name, lambda *a: [])
    now = 10_000_000.0
    if since is not None:
        w.last_runs = now - since
    w.once(now)
    assert bool(calls) is ran, cell
