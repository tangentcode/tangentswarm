"""The Project 6 worker cap on every launch path (tangentswarm #285). No network, no tmux."""
import threading
import time

import pytest

from tangentswarm import p6cap, p6launch as L, p6merge, parking

from test_p6launch import AFTER, TITLE, TS, World
from test_parking import FakeHost, FakeSP, parked_ops

METH = 'tangentcode/methodology'


def at_cap():
    return f"{p6cap.LIVE_TARGET} live Project 6 workers (cap {p6cap.LIVE_TARGET})"


# -- one source of truth --------------------------------------------------------------------

def test_the_cap_has_one_source_and_the_pull_reads_it(monkeypatch):
    from test_p6merge import World as MergeWorld, full as merged
    assert not hasattr(p6merge, 'LIVE_TARGET')  # no second copy of the cap
    monkeypatch.setattr(p6cap, 'LIVE_TARGET', 2)
    assert p6cap.full(live=lambda: 1) is None
    assert '2 live' in p6cap.full(live=lambda: 2)
    mw = MergeWorld([merged()], live=1)  # the pull reads the same cap: 2 - 1 = one free slot
    mw.run()
    assert len(mw.launched) == 1


def test_a_count_that_cannot_be_read_holds_the_start():
    def boom():
        raise OSError('no tmux')
    assert 'cannot count' in p6cap.full(live=boom)


# -- the launch: P6Launcher.run is the one launch function ----------------------------------

def test_a_direct_launch_over_the_cap_is_queued_and_nothing_is_made(tmp_path):
    w_ = World(tmp_path)
    with pytest.raises(L.AtCap, match='queued'):
        w_.launcher(cap=at_cap, after=AFTER).run()
    assert w_.writes() == [] and w_.starts == [] and w_.worktrees == []
    rec = L.held()[f'{TS}#98']
    assert rec['issue'] == 98 and rec['after'] == AFTER and 'cap' in rec['why']
    assert (TS, 98) in L.in_flight()  # the pull does not pick it again


def test_execute_of_a_launch_over_the_cap_is_held_with_no_methbot_exception(tmp_path):
    told = []

    class Capped:
        def __init__(self, repo, n, title, **kw):
            self.kw = kw

        def run(self):
            L.hold(TS, 98, TITLE, after=self.kw.get('after'))
            raise L.AtCap('the worker cap holds the start')
    out = L.execute({'repo': TS, 'issue': 98, 'title': TITLE, 'after': AFTER}, launcher=Capped,
                    tell=lambda *a, **k: told.append(a) or True)
    assert out['ok'] and 'cap' in out['held'] and told == []


def test_a_launch_under_the_cap_starts_and_drops_its_held_record(tmp_path):
    L.hold(TS, 98, TITLE, why='cap', now=1.0)
    w_ = World(tmp_path)
    w_.launcher(cap=lambda: None).run()
    assert len(w_.starts) == 1 and L.held() == {}


def test_two_launches_at_once_cannot_both_take_the_last_slot(tmp_path, monkeypatch):
    """Interleaving: both launches see one free slot; the cap lock makes the second recheck
    after the first started, so only one starts."""
    monkeypatch.setattr(p6cap, 'LIVE_TARGET', 1)
    live = []

    def start(window, wt, path):
        time.sleep(0.2)  # the second launch runs meanwhile
        live.append(window)
        return {'window': window, 'pane': '%9', 'unit': 'u'}
    a, b = World(tmp_path / 'a', start=start), World(tmp_path / 'b', repo=METH, start=start)  # two issues
    (tmp_path / 'a').mkdir()
    (tmp_path / 'b').mkdir()
    errs = []

    def go(world, n):
        try:
            world.launcher(cap=lambda: p6cap.full(live=lambda: len(live))).run()
        except L.AtCap as e:
            errs.append(str(e))
    ts = [threading.Thread(target=go, args=(x, 98)) for x in (a, b)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(live) == 1 and len(errs) == 1


def test_a_launch_waits_for_the_lock_then_is_held_when_it_cannot_get_it(tmp_path):
    w_ = World(tmp_path)

    class Busy:
        def __enter__(self):
            return False

        def __exit__(self, *a):
            return False
    with pytest.raises(L.AtCap, match='cap lock'):
        w_.launcher(cap=lambda: None, slot=Busy).run()
    assert w_.starts == [] and f'{TS}#98' in L.held()


def test_the_slot_lock_times_out_while_another_holds_it(tmp_path):
    path = tmp_path / 'cap.lock'
    with p6cap.slot(path=path) as got:
        assert got
        t = [0.0]
        with p6cap.slot(path=path, timeout=1, sleep=lambda s: t.__setitem__(0, t[0] + s),
                        clock=lambda: t[0]) as got2:
            assert got2 is False


# -- the held queue ---------------------------------------------------------------------------

def test_a_launch_held_twice_keeps_its_first_place():
    L.hold(TS, 98, TITLE, why='cap', now=5.0)
    L.hold(TS, 98, TITLE, why='cap again', now=9.0)
    assert L.held()[f'{TS}#98']['at'] == 5.0 and len(L.held()) == 1


def test_two_writers_of_the_held_queue_lose_no_record():
    def add(repo, base):
        for i in range(25):
            L.hold(repo, base + i, 't')
    ts = [threading.Thread(target=add, args=(TS, 0)), threading.Thread(target=add, args=(METH, 0)),
          threading.Thread(target=L.drop_held, args=(TS, 999))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(L.held()) == 50


def test_the_same_issue_number_in_two_repos_does_not_collide():
    L.hold(TS, 7, 'a', now=1.0)
    L.hold(METH, 7, 'b', now=2.0)
    assert set(L.held()) == {f'{TS}#7', f'{METH}#7'}
    assert {(TS, 7), (METH, 7)} <= L.in_flight()


def test_retry_queues_the_oldest_held_launches_while_a_slot_is_free(monkeypatch):
    monkeypatch.setattr(p6cap, 'LIVE_TARGET', 4)
    L.hold(TS, 3, 'c', now=3.0)
    L.hold(TS, 1, 'a', now=1.0, brief='/b.md')
    L.hold(METH, 2, 'b', now=2.0)
    sent = []
    done, left = L.retry_held(live=lambda: 2, flying=set, out=lambda s: None,
                              submit=lambda op, cwd, **kw: sent.append(kw) or {'queued': 'r'})
    assert [(k['repo'], k['issue']) for k in sent] == [(TS, 1), (METH, 2)]
    assert sent[0]['brief'] == '/b.md' and sent[0]['held_at'] == 1.0
    assert done == [f'{TS}#1', f'{METH}#2'] and left == 1 and set(L.held()) == {f'{TS}#3'}


def test_retry_keeps_a_launch_whose_spool_write_failed():
    L.hold(TS, 1, 'a', now=1.0)

    def fail(op, cwd, **kw):
        raise OSError('disk full')
    done, left = L.retry_held(live=lambda: 0, flying=set, submit=fail, out=lambda s: None)
    assert done == [] and left == 1 and f'{TS}#1' in L.held()


def test_retry_queues_nothing_at_the_cap_and_keeps_a_launch_that_is_in_the_spool():
    L.hold(TS, 1, 'a', now=1.0)
    L.hold(TS, 2, 'b', now=2.0)
    sent = []
    done, left = L.retry_held(live=lambda: p6cap.LIVE_TARGET - 1, flying=lambda: {(TS, 1)},
                              submit=lambda *a, **k: sent.append(k), out=lambda s: None)
    assert sent == [] and done == [] and set(L.held()) == {f'{TS}#1', f'{TS}#2'}


def test_a_retry_while_the_held_request_still_ends_keeps_its_record(tmp_path):
    """Codex on PR #292: the launch writes its held record, then a retry pass runs while its
    own spool request is still there. The record must outlive that request."""
    w_ = World(tmp_path)
    with pytest.raises(L.AtCap):
        w_.launcher(cap=at_cap).run()
    L.retry_held(live=lambda: 0, flying=lambda: {(TS, 98)}, submit=lambda *a, **k: None, out=lambda s: None)
    assert f'{TS}#98' in L.held()  # the original request ends now; the next pass queues it
    sent = []
    L.retry_held(live=lambda: 0, flying=set, submit=lambda op, cwd, **k: sent.append(k), out=lambda s: None)
    assert [(k['repo'], k['issue']) for k in sent] == [(TS, 98)]


def test_a_requeued_launch_carries_its_place_into_the_launcher():
    seen = []

    def make(repo, n, title, **kw):
        seen.append(kw)

        class R:
            def run(self):
                return []
        return R()
    L.execute({'repo': TS, 'issue': 98, 'title': TITLE, 'held_at': 4.0, 'after': AFTER}, launcher=make)
    assert seen == [{'held_at': 4.0, 'after': AFTER}]


# -- the resume: parking._wake of a Project 6 worker ------------------------------------------

def test_a_resume_of_a_project_6_worker_over_the_cap_is_held(tmp_path):
    ops, _ = parked_ops(tmp_path)
    host = FakeHost(ops)
    ok, note = parking.wake('%55', ops=ops, sp=FakeSP(), host=host, cap_fn=at_cap)
    assert not ok and parking.is_held(note) and 'cap' in note
    assert host.typed == [] and parking.find(pane='%55')  # still parked, nothing typed
    ok, note = parking.wake('%55', ops=ops, sp=FakeSP(), host=host, cap_fn=lambda: None)
    assert ok, note


# -- the daemon -------------------------------------------------------------------------------

def test_the_daemon_retries_the_held_launches_once_a_minute(tmp_path):
    from tangentswarm import promoted
    from test_promoted import G
    d = promoted.Promoter(g=G(tmp_path))
    calls = []
    for now in (100.0, 130.0, 161.0):
        d.retry_p6held(now=now, retry=lambda out: calls.append(now))
    assert calls == [100.0, 161.0]


# -- the held queue drains in the pick order (tangentswarm #311) ------------------------------

def _retry(free, **kw):
    sent = []
    done, left = L.retry_held(live=lambda: p6cap.LIVE_TARGET - free, flying=set, out=lambda s: None,
                              submit=lambda op, cwd, **k: sent.append((k['repo'], k['issue'])) or {'queued': 'r'},
                              **kw)
    return sent, done, left


def test_a_fast_track_launch_held_later_starts_first():
    L.hold(TS, 267, 'old plain', now=1.0, pick={'labels': [], 'ft': False})
    L.hold(TS, 278, 'old plain', now=2.0, pick={'labels': ['bug'], 'ft': False})
    L.hold(TS, 308, 'new fast-track', now=9.0, pick={'labels': ['fast-track'], 'ft': True})
    L.hold(METH, 307, 'new fast-track', now=8.0, pick={'labels': ['fast-track'], 'ft': True})
    sent, done, left = _retry(free=2)
    assert sent == [(METH, 307), (TS, 308)]  # fast-track by the lowest number, not by hold time
    assert left == 2 and set(L.held()) == {f'{TS}#267', f'{TS}#278'}


def test_the_milestone_due_date_comes_before_the_number_and_hold_time_only_breaks_ties():
    L.hold(TS, 5, 'no milestone', now=1.0, pick={'labels': []})
    L.hold(TS, 9, 'due soon', now=3.0, pick={'labels': [], 'due': '2026-12-10', 'milestone': 'm1'})
    L.hold(METH, 9, 'same key, held first', now=2.0, pick={'labels': [], 'due': '2026-12-10', 'milestone': 'm1'})
    sent, _, _ = _retry(free=3)
    assert sent == [(METH, 9), (TS, 9), (TS, 5)]


def test_a_record_held_before_the_pick_fields_sorts_as_a_plain_issue():
    L.hold(TS, 40, 'old record', now=1.0)  # written before #311: no pick fields
    L.hold(TS, 50, 'fast-track', now=2.0, pick={'labels': ['fast-track'], 'ft': True})
    assert _retry(free=1)[0] == [(TS, 50)]


def test_a_launch_held_again_keeps_its_place_and_takes_the_new_labels():
    L.hold(TS, 98, TITLE, now=5.0, pick={'labels': [], 'ft': False})
    L.hold(TS, 98, TITLE, now=9.0, pick={'labels': ['fast-track'], 'ft': True})
    rec = L.held()[f'{TS}#98']
    assert rec['at'] == 5.0 and rec['ft'] is True and rec['labels'] == ['fast-track']
    L.hold(TS, 98, TITLE, now=12.0)  # a hold without fields keeps the kept ones
    assert L.held()[f'{TS}#98']['ft'] is True


def test_the_launcher_keeps_the_issues_pick_fields_when_the_cap_holds_it(tmp_path):
    w_ = World(tmp_path, labels=['fast-track', 'bug'])
    with pytest.raises(L.AtCap):
        w_.launcher(cap=at_cap).run()
    rec = L.held()[f'{TS}#98']
    assert rec['ft'] is True and rec['labels'] == ['fast-track', 'bug']


def test_a_label_added_after_the_hold_is_read_again_before_the_order_is_used():
    """Class 1: the kept labels are stale. The fresh read just before the drain wins."""
    L.hold(TS, 10, 'plain', now=1.0, pick={'labels': [], 'ft': False})
    L.hold(TS, 20, 'made fast-track after its hold', now=2.0, pick={'labels': [], 'ft': False})
    asked = []

    def fresh(recs):
        asked.append(sorted(k for k, _ in recs))
        return {f'{TS}#20': L.pick_fields({'labels': {'nodes': [{'name': 'fast-track'}]}})}
    sent, _, _ = _retry(free=1, fresh=fresh)
    assert sent == [(TS, 20)] and asked == [[f'{TS}#10', f'{TS}#20']]


def test_a_failed_fresh_read_falls_back_to_the_kept_fields():
    L.hold(TS, 10, 'plain', now=1.0, pick={'labels': [], 'ft': False})
    L.hold(TS, 20, 'fast-track', now=2.0, pick={'labels': ['fast-track'], 'ft': True})
    lines = []

    def boom(recs):
        raise RuntimeError('rate limited')
    sent = []
    L.retry_held(live=lambda: p6cap.LIVE_TARGET - 1, flying=set, out=lines.append, fresh=boom,
                 submit=lambda op, cwd, **k: sent.append(k['issue']) or {'queued': 'r'})
    assert sent == [20] and any('cannot read' in x for x in lines)


def test_no_fresh_read_without_a_free_slot_or_with_one_launch_waiting():
    asked = []
    fresh = lambda recs: asked.append(recs) or {}  # noqa: E731
    L.hold(TS, 1, 'a', now=1.0)
    _retry(free=1, fresh=fresh)  # one launch waits: the order does not matter
    L.hold(TS, 2, 'b', now=2.0)
    L.hold(TS, 3, 'c', now=3.0)
    _retry(free=0, fresh=fresh)  # no slot: nothing starts
    assert asked == []


def test_read_pick_keys_the_same_number_in_two_repos_apart():
    """Class 4: the fresh fields are keyed by repo and number, never by a bare number."""
    L.hold(TS, 7, 'a', now=1.0)
    L.hold(METH, 7, 'b', now=2.0)
    qs = []

    def gql(q):
        qs.append(q)
        assert '"tangentcode"' in q and '"tangentswarm"' in q and '"methodology"' in q
        return {'i0': {'issue': {'labels': {'nodes': []}, 'milestone': None}},
                'i1': {'issue': {'labels': {'nodes': [{'name': 'fast-track'}]},
                                 'milestone': {'title': 'm', 'dueOn': '2026-12-31T00:00:00Z'}}}}
    recs = sorted(L.held().items())
    got = L.read_pick(recs, gql=gql)
    assert len(qs) == 1
    assert got[recs[0][0]]['ft'] is False
    assert got[recs[1][0]] == {'labels': ['fast-track'], 'ft': True, 'due': '2026-12-31', 'milestone': 'm'}
    assert recs[1][0] == f'{TS}#7' and _retry(free=1, fresh=lambda r: got)[0] == [(TS, 7)]


def test_read_pick_skips_an_issue_it_cannot_read():
    L.hold(TS, 7, 'a', now=1.0)
    assert L.read_pick(list(L.held().items()), gql=lambda q: {'i0': {'issue': None}}) == {}


def test_the_daemon_reads_the_labels_again_before_it_drains(tmp_path, monkeypatch):
    from tangentswarm import promoted
    from test_promoted import G
    seen = []
    monkeypatch.setattr(L, 'held', lambda path=None: {'x': {}})
    monkeypatch.setattr(L, 'retry_held', lambda **kw: seen.append(kw.get('fresh')))
    promoted.Promoter(g=G(tmp_path)).retry_p6held(now=100.0)
    assert seen == [L.read_pick]
