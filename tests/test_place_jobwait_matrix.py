"""State matrix of tangentswarm #475 (matrix rule #243): the progress limit of the Staging
place's gate when it waits on worker jobs only (platform #864 held the place 15 hours).

Axes:
  - the gate's waits: screenshots (7a), body template (7b), status text (body:), a job and a
    CI wait mixed (not jobs only);
  - how long the place waited on the jobs with no new head and no PR body change: fresh,
    past JOB_RECHECK, past JOB_WAIT, past JOB_TIMEOUT, past JOB_TIMEOUT but the body changed;
  - the worker: idle, busy, blocked on its /exit menu, parked, gone;
  - the PR in the place: unlabeled or human-review.
The Staging column is full (the place holds its one PR) in every cell: the gate step runs only
then. Not reachable: an empty Staging column (no gate step runs), the Ready head and the Auto
Review, Human Review and Final Review fill levels (the gate step reads none of them), Project 6
(no Merging place), and feature flags (the change reads none). The knobs are set here with
monkeypatch, never the defaults."""
import hashlib

import pytest

from tangentswarm import board, stall
from tangentswarm import stagingplace as S

from pairwise import each, pairs
from test_stagingplace import GREEN, F, G, H, card, ok, place

T = 10 ** 6
RECHECK, WAIT, TIMEOUT = 100, 1000, 5000
SHOTS = ('7a screenshots current', False, 'no image in body')
BODY = ('7b PR body template', False, 'where-to-see line: missing')
CI = ('5 CI green (Linux)', False, 'pending')
WAITS = {'7a': [SHOTS], '7a+7b': [SHOTS, BODY], 'status': [], 'mixed': [SHOTS, CI]}
WAITED = {'fresh': 0, 'recheck': RECHECK, 'wait': WAIT, 'timeout': TIMEOUT, 'timeout+body edit': TIMEOUT}
WORKER = ('idle', 'busy', 'blocked on exit menu', 'parked', 'gone')
LABELS = ((), ('human-review',))
JOBS = [w for w in WAITS if w != 'mixed']  # a CI wait too: the time and the worker are not read
STATE_MATRIX = pairs(JOBS, WAITED, WORKER, LABELS) + each(['mixed'], WAITED, WORKER, LABELS)


class Flow(F):
    def fail(self, p, reason, relay=None, text=None):
        self.texts = getattr(self, 'texts', []) + [text]
        return super().fail(p, reason, relay, text)


def sig(body):
    return hashlib.sha256(body.encode()).hexdigest()[:16]


@pytest.fixture(autouse=True)
def knobs(monkeypatch):
    monkeypatch.setattr(S, 'JOB_RECHECK', RECHECK)
    monkeypatch.setattr(S, 'JOB_WAIT', WAIT)
    monkeypatch.setattr(S, 'JOB_TIMEOUT', TIMEOUT)
    monkeypatch.setattr(S, 'TIMEOUT', 10 ** 9)          # the old gate timeout stays out of these cells


def setup(waits, waited, worker, labels, monkeypatch):
    rows = [r for r in GREEN if not (waits == 'mixed' and r[0].startswith('5 '))] + WAITS[waits]
    g = G(runs={H: {w: ok() for w in S.TESTS}}, rows=rows)
    body = 'edited body' if waited == 'timeout+body edit' else ''
    fetch = g['fetch']
    g['fetch'] = lambda n, refresh=False: dict(fetch(n, refresh), body=body)
    g['worker_state'] = lambda repo, n, branch: worker
    f = Flow(status='says it is on staging' if waits == 'status' else None)
    S.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'gate', 'started': T - 7200, 'gate_at': T - 10,
                                       'job_sig': sig(''), 'job_since': T - WAITED[waited]}})
    sent = []
    monkeypatch.setattr(stall, 'send', lambda text, k, pr=None, **kw: sent.append((text, k)) or (True, 'sent'))
    return g, f, card(5, labels=labels), sent


def expect(waits, waited, worker):
    """(leaves, a forced resend of the jobs) of one cell."""
    if waits == 'mixed':
        return False, False
    if waited == 'timeout':
        return True, False
    if waited in ('fresh', 'timeout+body edit'):
        return False, False
    if worker in ('parked', 'gone'):
        return False, True
    return False, waited == 'wait' and worker != 'busy'


@pytest.mark.parametrize('waits,waited,worker,labels', STATE_MATRIX)
def test_the_place_job_wait(monkeypatch, waits, waited, worker, labels):
    g, f, p, sent = setup(waits, waited, worker, labels, monkeypatch)
    out = []
    moved = place(g, f, out, now=T).run({board.STAGING: [p]})
    leaves, resend = expect(waits, waited, worker)
    if leaves:
        assert moved == [(5, board.IN_PROGRESS)] and S.load()['current'] is None
        assert len(sent) == 1 and '#5 held the one-at-a-time Merging place for 120 min' in sent[0][0]
        assert f'Its worker is {worker}' in sent[0][0]
        job = 'fix the body' if waits == 'status' else 'screenshot'
        assert 'Do these jobs' in f.texts[0] and job in f.texts[0].lower()   # it leaves with its jobs
        assert S.job_holder() is None                     # the park rule lets the worker go now
        return
    assert moved == [] and f.failed == [] and sent == []
    rec = S.load()['current']
    assert (True in f.again) == resend
    if waits == 'mixed':
        assert 'job_since' not in rec
    else:
        assert S.job_holder()['jobs'] and S.job_holder()['repo'] == g.get('repo', S.Place(g, f).repo)
    if waited == 'timeout+body edit' and waits != 'mixed':
        assert rec['job_since'] == T and rec['job_sig'] == sig('edited body')
        assert any('body changed' in line for line in out)
    # a duplicate pass (the same state again) sends nothing more
    again = list(f.again)
    place(g, f, out, now=T + 1).run({board.STAGING: [p]})
    assert f.again.count(True) == again.count(True)


@pytest.mark.parametrize('worker', WORKER)
def test_a_stall_notice_that_failed_is_not_recorded(monkeypatch, worker):
    """Class 3: the place still lets the PR go (it may not keep the place), and the notice
    is marked only once delivered."""
    g, f, p, _ = setup('7a', 'timeout', worker, (), monkeypatch)
    monkeypatch.setattr(stall, 'send', lambda *a, **k: (False, 'the POST failed'))
    out = []
    assert place(g, f, out, now=T).run({board.STAGING: [p]}) == [(5, board.IN_PROGRESS)]
    assert any('stall notice: the POST failed' in line for line in out)


@pytest.mark.parametrize('worker', WORKER)
def test_a_new_head_is_progress_and_the_place_lets_the_pr_go(monkeypatch, worker):
    g, f, p, sent = setup('7a', 'timeout', worker, (), monkeypatch)
    moved = place(g, f, [], now=T).run({board.STAGING: [card(5, head='d' * 40)]})
    assert moved == [(5, board.AUTO_REVIEW)] and sent == [] and S.job_holder() is None


@pytest.mark.parametrize('worker', WORKER)
def test_the_body_blocked_note_names_the_worker_state(monkeypatch, worker):
    g, f, p, _ = setup('7a+7b', 'fresh', worker, (), monkeypatch)
    S.save(dict(S.load(), current=dict(S.load()['current'], gate_at=0)))
    place(g, f, [], now=T).run({board.STAGING: [p]})
    assert f.worker == worker


def test_the_real_flow_body_alert_says_the_worker_state(monkeypatch):
    from tangentswarm import alerts, flow
    got = []
    monkeypatch.setattr(alerts, 'alert', lambda text, key, pr=None: got.append(text))
    fl = flow.Flow(dry_run=False, out=lambda line: None, g={})
    fl.body_alert(864, H, 3600, ['7b where-to-see line: missing'], worker='blocked on exit menu')
    assert 'its worker got the job (its worker is blocked on exit menu now)' in got[0]


def test_the_real_flow_resends_jobs_already_sent_only_when_asked(monkeypatch, tmp_path):
    from tangentswarm import flow, tick
    monkeypatch.setattr(tick, 'STATE_DIR', tmp_path)
    monkeypatch.setattr(flow, 'RELAY_DIR', tmp_path)
    fl = flow.Flow(dry_run=False, out=lambda line: None, g={})
    sent = []
    monkeypatch.setattr(fl, 'to_worker', lambda p, text, path: sent.append(text) or (False, 'resumed'))
    jobs = [('shots', 'take screenshots')]
    fl.worker_jobs(864, H, jobs)
    fl.worker_jobs(864, H, jobs)
    assert sent == ['take screenshots']                  # once per head
    fl.worker_jobs(864, H, jobs, again=True)
    assert sent == ['take screenshots'] * 2


def test_the_real_worker_state_reads_tmux_proc_and_the_parked_records(monkeypatch):
    from tangentswarm import livestate, parking
    panes = [dict(pane='%630', index=1, window='w', pid=10, cwd='/w')]
    table = {10: dict(ppid=1, comm='bash', cmd='bash'), 11: dict(ppid=10, comm='claude', cmd='claude')}
    monkeypatch.setattr(livestate, 'tmux_panes', lambda: panes)
    monkeypatch.setattr(livestate, 'procs', lambda: table)
    monkeypatch.setattr(livestate, 'sessions', lambda: {11: {'status': 'idle'}})
    monkeypatch.setattr(livestate, 'git_of', lambda cwd: ('tangentcode/platform', 'fix-864'))
    monkeypatch.setattr(livestate, 'capture', lambda pane: 'plain screen')
    real = S.REAL_WORKER_STATE
    assert real('tangentcode/platform', 864, 'fix-864') == 'idle'
    monkeypatch.setattr(livestate, 'sessions', lambda: {11: {'status': 'busy'}})
    assert real('tangentcode/platform', 864, 'fix-864') == 'busy'
    monkeypatch.setattr(livestate, 'blocked_kind', lambda text: 'exit_menu')
    assert real('tangentcode/platform', 864, 'fix-864') == 'blocked on exit menu'
    # class 4: the same branch in another repo is not this worker
    assert real('tangentcode/methodology', 864, 'fix-864') == 'gone'
    table.pop(11)
    monkeypatch.setattr(parking, 'find_of_pr', lambda repo=None, branch=None: {'pane': '%630'})
    assert real('tangentcode/platform', 864, 'fix-864') == 'parked'


@pytest.mark.parametrize('worker', WORKER)
def test_a_failed_stall_notice_is_retried_after_the_pr_left_until_it_is_delivered(monkeypatch, worker):
    """Codex on PR #481 (class 3): the PR leaves, so the retry lives outside the place record."""
    g, f, p, _ = setup('7a', 'timeout', worker, (), monkeypatch)
    tries = []
    monkeypatch.setattr(stall, 'send', lambda text, k, pr=None, **kw: tries.append(k) or (False, 'the POST failed'))
    assert place(g, f, [], now=T).run({board.STAGING: [p]}) == [(5, board.IN_PROGRESS)]
    assert S.load()['current'] is None and len(S.load()['stall_retry']) == 1
    place(g, f, [], now=T + 60).run({})                  # still failing: kept
    assert len(tries) == 2 and len(S.load()['stall_retry']) == 1
    monkeypatch.setattr(stall, 'send', lambda text, k, pr=None, **kw: tries.append(k) or (True, 'sent'))
    place(g, f, [], now=T + 120).run({})                 # delivered: removed
    assert len(tries) == 3 and 'stall_retry' not in S.load()
    place(g, f, [], now=T + 180).run({})                 # duplicate pass: nothing sent again
    assert len(tries) == 3 and '#5 held the one-at-a-time Merging place' not in ''.join(tries)
