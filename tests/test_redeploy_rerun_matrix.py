"""State matrix of tangentswarm #602 (matrix rule #243): the Merging place reruns a failed work
Redeploy run once, and sends the card back at once when the rerun fails too (not after the
90-minute gate TIMEOUT).

Axes:
  - the latest work Redeploy run when the gate waits on it: first attempt failed (no rerun
    yet), first attempt failed and the place reran it already (GitHub still shows attempt 1),
    the rerun runs, the rerun failed on the card's work sha, the rerun failed on another work
    sha, it passed since the gate read, a timed_out first attempt;
  - the rerun POST: it starts, or it fails;
  - the PR in the place: unlabeled or human-review.
The Staging column is full (the place holds its one PR) in every cell: the gate step runs only
then. Not reachable: an empty Staging column (no gate step runs), the Ready head and the Auto
Review, Human Review and Final Review fill levels (the gate step reads none of them), Project 6
(tangentswarm and methodology have no staging site and no Redeploy run), and feature flags (the
change reads none). The gate timeout is set here with monkeypatch, never the default."""
import itertools

import pytest

from tangentswarm import board, gatechecks
from tangentswarm import stagingplace as S

from pairwise import pairs
from test_stagingplace import GREEN, F, G, H, card, place

T = 10 ** 6
WORK = 'W' * 40
OTHER = 'X' * 40
ROW6 = ('6 deployed + served', False, f"{gatechecks.REDEPLOY_FAILED} (work {WORK[:8]})")
RUNS = {
    'first failed': dict(head_sha=WORK, status='completed', conclusion='failure', run_attempt=1),
    'first timed out': dict(head_sha=WORK, status='completed', conclusion='timed_out', run_attempt=1),
    'rerun sent': dict(head_sha=WORK, status='completed', conclusion='failure', run_attempt=1),
    'rerun sent, past the wait': dict(head_sha=WORK, status='completed', conclusion='failure', run_attempt=1),
    'rerun runs': dict(head_sha=WORK, status='in_progress', conclusion=None, run_attempt=2),
    'another run runs': dict(head_sha=WORK, status='in_progress', conclusion=None, run_attempt=1),
    'rerun failed': dict(head_sha=WORK, status='completed', conclusion='failure', run_attempt=2),
    'rerun failed, other sha': dict(head_sha=OTHER, status='completed', conclusion='failure', run_attempt=2),
    'passed since': dict(head_sha=WORK, status='completed', conclusion='success', run_attempt=1),
}
POST = ('starts', 'fails')
LABELS = ((), ('human-review',))
GATE_TIMEOUT, RERUN_WAIT = 5000, 900
AGE = {'fresh': 30, 'past the gate timeout': GATE_TIMEOUT + 10}  # how long the gate waited
# the first failure is rerun: the POST and the age change what comes next. No other run is sent.
FIRST = ('first failed', 'first timed out')
STATE_MATRIX = ([(*cell, LABELS[i % 2], age) for i, (*cell, age) in
                 enumerate(itertools.product(FIRST, POST, AGE))]
                + pairs([r for r in RUNS if r not in FIRST], POST, LABELS, AGE))
# the place's own rerun record (it started the rerun): 20 s ago, or past REDEPLOY_WAIT
RECORD = {'rerun sent': 20, 'rerun runs': 20, 'rerun sent, past the wait': RERUN_WAIT + 1}


@pytest.fixture(autouse=True)
def knobs(monkeypatch):
    monkeypatch.setattr(S, 'TIMEOUT', GATE_TIMEOUT)
    monkeypatch.setattr(S, 'REDEPLOY_WAIT', RERUN_WAIT)


def setup(state, post, repo='tangentcode/platform', age='fresh'):
    g = G(rows=GREEN + [ROW6])
    g['repo'] = repo
    run = dict(RUNS[state], id=77, html_url='https://github.com/x/runs/77', job='redeploy-site')
    g['place_redeploy'] = lambda r: dict(run)
    g.reruns = []
    g['place_rerun'] = lambda r, rid: g.reruns.append((r, rid)) or (None if post == 'starts' else 'HTTP 500')
    g['place_log'] = lambda r, run: 'smoke fail: GET / expected 302 got 500'
    d = {'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'gate', 'started': T - 60, 'gate_at': T - AGE[age],
                                    'work': WORK}}
    if state in RECORD:
        d['redeploy_rerun'] = {f"{repo}:{WORK}": {'run': 77, 'pr': 5, 'at': T - RECORD[state]}}
    S.save(d)
    return g


def run_place(g, f, now=T, labels=()):
    out = []
    g.setdefault('place_prestage', f.prestage)
    pl = S.Place(g, f, out=out.append, now=lambda: now, repo=g['repo'])
    return pl.run({board.STAGING: [card(5, labels=labels)]}), out


@pytest.mark.parametrize('state,post,labels,age', STATE_MATRIX)
def test_a_failed_redeploy_is_rerun_once_then_sent_back(state, post, labels, age):
    g = setup(state, post, age=age)
    f = F()
    moved, out = run_place(g, f, labels=labels)
    d = S.load()
    key = f"{g['repo']}:{WORK}"
    first = state in FIRST
    if first:
        assert g.reruns == [(g['repo'], 77)]
        assert (key in d.get('redeploy_rerun', {})) == (post == 'starts')  # class 3: the outcome only
    else:
        assert g.reruns == []
    if state == 'rerun failed':
        assert moved == [(5, board.IN_PROGRESS)] and d['current'] is None
        reason = f.failed[0][1]
        assert 'failed again after one rerun' in reason and 'redeploy-site' in reason
        assert any('smoke fail: GET / expected 302 got 500' in body for _, body in g.comments)
        return
    # Codex on PR #603: the place's own rerun holds the card past the gate timeout (bounded)
    rerunning = (first and post == 'starts') or state in ('rerun sent', 'rerun runs')
    if age == 'fresh' or rerunning:
        assert moved == [] and d['current']['pr'] == 5  # it holds
        return
    assert moved == [(5, board.IN_PROGRESS)] and 'the gate still waits' in f.failed[0][1]


def test_a_duplicate_pass_reruns_once_and_the_second_failure_sends_back_with_no_wait():
    """The acceptance of #602: one rerun, then a send-back on the second failure; no 90 min."""
    g = setup('first failed', 'starts')
    f = F()
    run_place(g, f, now=T)
    run_place(g, f, now=T + 60)  # a duplicate pass: GitHub still shows attempt 1
    assert g.reruns == [(g['repo'], 77)]
    g['place_redeploy'] = lambda r: dict(RUNS['rerun failed'], id=77, job='redeploy-site')
    moved, _ = run_place(g, f, now=T + 300)
    assert moved == [(5, board.IN_PROGRESS)]
    assert g.reruns == [(g['repo'], 77)]


def test_a_failed_rerun_post_is_tried_again_next_pass():
    g = setup('first failed', 'fails')
    f = F()
    run_place(g, f)
    g['place_rerun'] = lambda r, rid: g.reruns.append((r, rid)) or None
    run_place(g, f, now=T + 60)
    assert g.reruns == [(g['repo'], 77), (g['repo'], 77)]
    assert f"{g['repo']}:{WORK}" in S.load()['redeploy_rerun']


def test_the_same_sha_in_another_repo_is_not_a_rerun_of_this_one():
    """Class 4: the rerun record is keyed by repo and work sha."""
    g = setup('first failed', 'starts')
    S.save(dict(S.load(), redeploy_rerun={f"other/repo:{WORK}": {'run': 77, 'pr': 5, 'at': T}}))
    run_place(g, F())
    assert g.reruns == [(g['repo'], 77)]


def test_the_run_is_read_again_at_the_rerun():
    """Class 1: the gate read a failure, but the rerun that someone started already passed."""
    g = setup('passed since', 'starts')
    moved, _ = run_place(g, F())
    assert g.reruns == [] and moved == []


def test_an_old_rerun_record_is_dropped():
    g = setup('first failed', 'starts')
    S.save(dict(S.load(), redeploy_rerun={f"{g['repo']}:{OTHER}": {'run': 1, 'at': T - S.REDEPLOY_KEEP}}))
    run_place(g, F())
    assert list(S.load()['redeploy_rerun']) == [f"{g['repo']}:{WORK}"]


def test_dry_run_reruns_nothing():
    g = setup('first failed', 'starts')
    out = []
    S.Place(g, F(), dry_run=True, out=out.append, now=lambda: T, repo=g['repo']).run(
        {board.STAGING: [card(5)]})
    assert g.reruns == [] and any('would rerun' in line for line in out)
