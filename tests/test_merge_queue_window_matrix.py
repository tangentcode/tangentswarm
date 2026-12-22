"""tangentswarm #779: the state matrix of the Merge Queue indicator and its tmux window.

The change reads the Merging place (Staging column, cap 1) and its waiting list (the Merge
Queue column), the local run record of the PR in the place, and the window flag. It never moves
a card. The cells it can reach:
- Staging: empty, or full (the place holds one PR, in each step);
- Merge Queue: empty, partly full (one PR), full (several PRs);
- the place repo's test mode: local (a run record) or github (none);
- Project 4 (the place, with staging) and Project 6 (no staging place: its PRs never enter, so
  the place record stays empty for them);
- the flag SWARM_MERGE_QUEUE_WINDOW: on (a name) and off ('').
Auto Review, Ready, Human Review and Final Review, and the labels at the head of Ready, are not
read by this change: the place and its waiting list are the only inputs.
"""
import pytest

from tangentswarm import advance, localtests, mergequeue as mq, promoted, stagingplace

H, H2, H3 = 'a' * 40, 'b' * 40, 'c' * 40

EMPTY_Q = {}
ONE_Q = {'21': {'head': H2, 'since': 700}}
FULL_Q = {'21': {'head': H2, 'since': 700}, '22': {'head': H3, 'since': 760}, '23': {'head': H3, 'since': 720}}


def cur(step, changed=500):
    return {'pr': 20, 'head': H, 'step': step, 'changed': changed, 'note': f'place: #20 {step}'}


# (name, staging (place current), merge queue (waiting), run record status or None (github mode),
#  want state, want icon, want text, want since)
STATE_MATRIX = [
    ('staging empty, queue empty (P4 idle, or P6)', None, EMPTY_Q, None, 'empty', 'ok', 'empty', 400),
    ('staging empty, queue partly full', None, ONE_Q, None, 'waiting', 'idle', '1 waiting', 700),
    ('staging empty, queue full', None, FULL_Q, None, 'waiting', 'idle', '3 waiting', 760),
    ('staging full (tests, local), queue empty', cur('tests'), EMPTY_Q, 'running', 'running', 'working', '#20 tests', 900),
    ('staging full (tests, github), queue empty', cur('tests'), EMPTY_Q, None, 'running', 'working', '#20 tests', 500),
    ('staging full (tests, local red), queue partly full', cur('tests'), ONE_Q, 'fail', 'running', 'error', '#20 tests', 900),
    ('staging full (deploy), queue full', cur('deploy'), FULL_Q, 'pass', 'running', 'working', '#20 deploy', 900),
    ('staging full (served), queue partly full', cur('served'), ONE_Q, None, 'running', 'working', '#20 served', 500),
    ('staging full (gate), queue empty', cur('gate', changed=950), EMPTY_Q, 'pass', 'running', 'working', '#20 gate', 950),
]


@pytest.mark.parametrize('name,current,waiting,run,state,icon,text,since', STATE_MATRIX, ids=[r[0] for r in STATE_MATRIX])
def test_state_matrix(tmp_path, name, current, waiting, run, state, icon, text, since):
    stagingplace.save({'current': current, 'waiting': waiting, 'left': {'pr': 19, 'to': 'Ready', 'at': 400}})
    if run:
        log = tmp_path / 'run.log'
        log.write_text('x\n')
        import os
        os.utime(log, (900, 900))
        localtests.repo_dir(advance.REPO).mkdir(parents=True, exist_ok=True)
        localtests.write_state(advance.REPO, H, {'repo': advance.REPO, 'pr': 20, 'head': H, 'status': run,
                                                 'started': 600, 'log': str(log), 'groups': []})
    st = mq.status()
    assert (st['state'], st['icon'], st['text'], st['since']) == (state, icon, text, since)
    if waiting and current:
        assert all(f'#{n}' in st['note'] for n in waiting)


class Stop(BaseException):  # not an Exception: run() keeps the daemon alive on those
    pass


class OnePass:
    def __init__(self, dry):
        self.dry = dry
        self.passes = 0

    def requeue_skipped(self):
        pass

    def once(self, retry=False):
        self.passes += 1
        if self.passes > 2:
            raise Stop()
        return 'idle'


@pytest.mark.parametrize('dry,flag,want', [
    (False, 'merge-queue', ['ensure', 'ensure']),  # flag on: each pass looks for the window
    (False, '', ['ensure', 'ensure']),             # flag off: ensure_window says 'off' and makes none
    (True, 'merge-queue', []),                     # a dry run makes no window
])
def test_the_daemon_keeps_the_window_after_each_pass(monkeypatch, dry, flag, want):
    calls = []
    monkeypatch.setattr(mq, 'WINDOW', flag)
    monkeypatch.setattr(promoted.signal, 'signal', lambda *a: None)
    monkeypatch.setattr(promoted, 'start_spool_thread', lambda p: None)
    monkeypatch.setattr(promoted, 'WATCH', False)
    monkeypatch.setattr(promoted, 'tell_stalls', lambda: None)
    monkeypatch.setattr(promoted, 'keep_queue_window', lambda: calls.append('ensure'))
    with pytest.raises(Stop):
        promoted.run(OnePass(dry), poll=1, sleep=lambda s: None)
    assert calls == want


def test_the_flag_off_makes_no_tmux_call(monkeypatch):
    monkeypatch.setattr(mq, 'WINDOW', '')
    seen = []
    assert mq.ensure_window('agents', run=lambda *a, **kw: seen.append(a)) == 'off' and seen == []
