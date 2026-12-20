"""tangentswarm #754: the MinBot safety net of the cascade (Cascade.lost_minbot, minbotnet).

A platform PR in Auto Review that is Codex clean on its head and has no MinBot result for that
head gets its MinBot check queued again once it stayed so for minbotnet.LOST_AFTER s.

State matrix (the cells this change can reach):
  column       Auto Review (the net acts), Merge Queue (it passed: never), empty Auto Review
  Codex        clean on the head, findings, pending (no result)
  MinBot       no result, a failed check on the head, a failed check on an older head, a pass
               that waits for the Staging place on the head
  time         first seen, seen less than LOST_AFTER ago, more; queued less than LOST_AFTER ago
  head         the same, a new head since the last pass
  outcome      the queue write works, it fails (no record of a queue: the next pass tries again)
  run          apply, dry run
Unreachable: Ready, Human Review, Final Review and Staging (the step reads only Auto Review and
Merge Queue); Project 6 (its board pass checks Auto Review every few minutes; the cascade is
platform only); feature flags (the step reads none; SWARM_MINBOT_LOST_AFTER is a value and is
set here with monkeypatch).
"""
import json

import pytest

from tangentswarm import advance as A, board, eventdb, flow, gatelock, minbotnet, promoted, stagingplace
from test_advance import Gate, H, cascade_ar, codex_pr, head_thread

LOST = 120  # set here, never the configured value (AGENTS.md #321)
T0 = 1_800_000_000.0
NEW = 'c' * 40


@pytest.fixture
def net(monkeypatch, tmp_path):
    monkeypatch.setattr(minbotnet, 'LOST_AFTER', LOST)
    monkeypatch.setattr(promoted, 'BIN', tmp_path / 'bin')
    monkeypatch.setattr(flow, 'load_pull', lambda: None)
    clock = [T0]
    monkeypatch.setattr(minbotnet.time, 'time', lambda: clock[0])
    return clock


def setup(monkeypatch, col=board.AUTO_REVIEW, head=H, d=None):
    cols = {board.AUTO_REVIEW: [], board.MERGE_QUEUE: [], board.STAGING: [], board.HUMAN_REVIEW: []}
    cols[col].append(dict(number=7, head=head, item='I7'))
    monkeypatch.setattr(promoted, 'read_columns', lambda gql, ft_state=None: cols)
    g = Gate(cols, details={7: d or codex_pr(head=head)})
    c, out = cascade_ar(cols, g)
    c.back_to_rework = lambda p, d: False  # the net on its own: no rework relay (no gh)
    return cols, g, c, out


def queued():
    return [r['argv'][1:] for _, r in gatelock.queued()]


def wait_place(head):
    data = stagingplace.load()
    data['waiting']['7'] = {'head': head}
    stagingplace.PATH.write_text(json.dumps(data))


# (name, column, Codex read, MinBot record, passes [(dt since T0)], want queued after the last pass)
STATE_MATRIX = [
    ('AR clean, no result, first pass', board.AUTO_REVIEW, 'clean', None, [0], False),
    ('AR clean, no result, before LOST_AFTER', board.AUTO_REVIEW, 'clean', None, [0, LOST - 1], False),
    ('AR clean, no result, after LOST_AFTER', board.AUTO_REVIEW, 'clean', None, [0, LOST], True),
    ('AR findings on the head', board.AUTO_REVIEW, 'findings', None, [0, LOST], False),
    ('AR Codex pending', board.AUTO_REVIEW, 'pending', None, [0, LOST], False),
    ('AR failed check on the head', board.AUTO_REVIEW, 'clean', 'failed-head', [0, LOST], False),
    ('AR failed check on an older head', board.AUTO_REVIEW, 'clean', 'failed-old', [0, LOST], True),
    ('AR pass that waits for the place', board.AUTO_REVIEW, 'clean', 'waits', [0, LOST], False),
    ('Merge Queue clean, no record', board.MERGE_QUEUE, 'clean', None, [0, LOST], False),
]


@pytest.mark.parametrize('name, col, codex, record, passes, want', STATE_MATRIX, ids=[r[0] for r in STATE_MATRIX])
def test_minbot_net_matrix(net, monkeypatch, name, col, codex, record, passes, want):
    d = {'clean': codex_pr(), 'pending': codex_pr(comments=[]),
         'findings': codex_pr(threads=[head_thread()])}[codex]
    cols, g, c, out = setup(monkeypatch, col=col, d=d)
    if record == 'failed-head':
        A.save_failed(7, A.minbot_state(d))
    if record == 'failed-old':
        A.save_failed(7, dict(A.minbot_state(d), head='b' * 40))
    if record == 'waits':
        wait_place(H)
    monkeypatch.setattr(c, 'retry_minbot', lambda *a, **k: False)  # the net, not the retry
    for dt in passes:
        net[0] = T0 + dt
        c.auto_review(cols)
    assert (queued() == [['--minbot', '7']]) is want, out
    rows = eventdb.store().rows("event='minbot-net'")
    assert len(rows) == (1 if want else 0)


def test_the_net_queues_at_most_once_per_lost_after_and_again_after(net, monkeypatch):
    cols, g, c, out = setup(monkeypatch)
    monkeypatch.setattr(c, 'retry_minbot', lambda *a, **k: False)
    for dt in (0, LOST):
        net[0] = T0 + dt
        c.auto_review(cols)
    assert queued() == [['--minbot', '7']]
    gatelock.drain(lambda a: 0, lambda s: None)  # the check ran, and (here) left no result
    net[0] = T0 + LOST + LOST - 1
    c.auto_review(cols)
    assert queued() == []
    net[0] = T0 + 2 * LOST
    c.auto_review(cols)
    assert queued() == [['--minbot', '7']]


def test_a_new_head_starts_the_wait_again(net, monkeypatch):
    cols, g, c, out = setup(monkeypatch)
    monkeypatch.setattr(c, 'retry_minbot', lambda *a, **k: False)
    c.auto_review(cols)
    cols[board.AUTO_REVIEW][0]['head'] = NEW
    g.details[7] = codex_pr(head=NEW)
    net[0] = T0 + LOST
    c.auto_review(cols)
    assert queued() == [] and minbotnet.load()[f"{A.REPO}#7"] == {'head': NEW, 'seen': T0 + LOST}


def test_a_failed_queue_write_records_no_queue_and_the_next_pass_tries_again(net, monkeypatch):
    cols, g, c, out = setup(monkeypatch)
    monkeypatch.setattr(c, 'retry_minbot', lambda *a, **k: False)
    c.auto_review(cols)
    real = gatelock.enqueue

    def fail(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr(gatelock, 'enqueue', fail)
    net[0] = T0 + LOST
    c.auto_review(cols)
    assert 'queued' not in minbotnet.load()[f"{A.REPO}#7"] and any('NOT queued' in s for s in out)
    monkeypatch.setattr(gatelock, 'enqueue', real)
    net[0] = T0 + LOST + 1
    c.auto_review(cols)
    assert queued() == [['--minbot', '7']]


def test_a_dry_run_queues_nothing_and_writes_no_record(net, monkeypatch):
    cols, g, c, out = setup(monkeypatch)
    c.dry = True
    monkeypatch.setattr(c, 'retry_minbot', lambda *a, **k: False)
    for dt in (0, LOST):
        net[0] = T0 + dt
        c.auto_review(cols)
    assert queued() == [] and minbotnet.load() == {}


def test_a_pr_that_left_the_net_is_forgotten(net, monkeypatch):
    """A PR that got a result (or left Auto Review) loses its record, so a later stay waits
    the full LOST_AFTER again."""
    cols, g, c, out = setup(monkeypatch)
    monkeypatch.setattr(c, 'retry_minbot', lambda *a, **k: False)
    c.auto_review(cols)
    assert f"{A.REPO}#7" in minbotnet.load()
    wait_place(H)
    c.auto_review(cols)
    assert minbotnet.load() == {}


def test_the_record_is_keyed_by_repo(net):
    """AGENTS.md class 4: the same number in two repos does not collide."""
    minbotnet.check('o/a', 7, H, lambda: None, now=T0)
    minbotnet.check('o/b', 7, H, lambda: None, now=T0 + 50)
    assert minbotnet.check('o/a', 7, H, lambda: None, now=T0 + LOST)  # due: seen at T0
    assert minbotnet.check('o/b', 7, H, lambda: None, now=T0 + LOST) is None  # seen at T0 + 50
    minbotnet.prune('o/a', [])
    assert list(minbotnet.load()) == ['o/b#7']


def test_a_new_head_during_the_queue_write_is_not_marked_queued(net):
    """AGENTS.md class 1: the head changed between the due check and the mark."""
    minbotnet.check('o/a', 7, H, lambda: None, now=T0)

    def push():
        minbotnet.check('o/a', 7, NEW, lambda: None, now=T0 + LOST)
    assert minbotnet.check('o/a', 7, H, push, now=T0 + LOST)
    assert minbotnet.load()['o/a#7'] == {'head': NEW, 'seen': T0 + LOST}


# -- Codex on PR #759: the daemon runs the cascade for a due record (an idle board) -----------

def promoter(monkeypatch, queued_ok=True):
    p = promoted.Promoter(g={})
    p.last_main = 'm' * 40
    calls = []

    def q():
        calls.append(1)
        return 'queued for swarm-promoted' if queued_ok else 'NOT queued (disk full)'
    monkeypatch.setattr(A, 'queue_cascade', q)
    monkeypatch.setattr(A, 'flag_rerun', lambda by='': None)
    monkeypatch.setattr(promoted, 'waiters_due', lambda now: None)
    return p, calls


# (name, record (dt seen, dt queued or None), dt since the last cascade, want a cascade reason)
DAEMON_MATRIX = [
    ('no record', None, 10 ** 6, False),
    ('seen, not yet due', (LOST - 1, None), 10 ** 6, False),
    ('seen, due, idle board', (LOST, None), 10 ** 6, True),
    ('due, queued by the net just now', (2 * LOST, 1), 10 ** 6, False),
    ('due, queued long ago', (3 * LOST, LOST), 10 ** 6, True),
]


@pytest.mark.parametrize('name, rec, since, want', DAEMON_MATRIX, ids=[r[0] for r in DAEMON_MATRIX])
def test_the_daemon_runs_the_cascade_for_a_due_net_record(net, monkeypatch, name, rec, since, want):
    p, calls = promoter(monkeypatch)
    now = T0 + 10 ** 5
    p.cascade_at = now - since
    if rec:
        r = {'head': H, 'seen': now - rec[0]}
        if rec[1] is not None:
            r['queued'] = now - rec[1]
        minbotnet._update(lambda d: d.update({f"{A.REPO}#7": r}))
    why = p.cascade_due({}, False, now=now)
    assert bool(why and 'MinBot safety net' in why) is want, why


def test_the_daemon_kicks_a_record_once_per_lost_after_and_only_after_a_queued_cascade(net, monkeypatch):
    p, calls = promoter(monkeypatch, queued_ok=False)
    now = T0 + 10 ** 5
    minbotnet._update(lambda d: d.update({f"{A.REPO}#7": {'head': H, 'seen': now - LOST}}))
    why = p.cascade_due({}, False, now=now)
    p.queue_cascade(why, now=now)  # the queue write fails: the record is not marked
    assert p.cascade_due({}, False, now=now + 1)
    monkeypatch.setattr(A, 'queue_cascade', lambda: 'queued for swarm-promoted')
    p.queue_cascade(why, now=now + 1)
    # the cascade failed to act (the record stays due): no cascade loop, at most once per LOST_AFTER
    assert p.cascade_due({}, False, now=now + LOST) is None
    assert 'MinBot safety net' in p.cascade_due({}, False, now=now + 1 + LOST)


def test_an_empty_auto_review_prunes_the_net(net, monkeypatch):
    """Neighbor: the PR left Auto Review; with no other PR there, the record must not stay due."""
    cols, g, c, out = setup(monkeypatch)
    monkeypatch.setattr(c, 'retry_minbot', lambda *a, **k: False)
    c.auto_review(cols)
    assert minbotnet.load()
    cols[board.AUTO_REVIEW].clear()
    c.auto_review(cols)
    assert minbotnet.load() == {} and minbotnet.due(T0 + 10 * LOST) == []
