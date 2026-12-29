"""tangentswarm #967: debounced cascades, the skip of an unchanged cascade, one process for the
board passes of a round, and one ps for a look at many panes.

State matrix: the skip looks at the content of the board cache, not at a count or a cap. So the
cells are: each column empty, partly full and full, unlabeled and human-review PRs at the head of
Ready in both orders, each one unchanged (skip) and changed (run). The per-board passes run on
Project 4 and Project 6. The changed code reads no feature flag (SWARM_PRESTAGING, SWARM_WATCH).
"""
import json
import subprocess
from types import SimpleNamespace

import pytest

from tangentswarm import (advance as A, agents, board, boardcache, cascadegate as C, eventdb, gatelock, limitq,
                          promoted as P, readysweep, stagingplace)

NOW = 1_000_000.0
CASCADE = [str(P.BIN / 'swarm-advance'), '--cascade', '--if-flagged']


def real_queue(qdir=None):  # conftest replaces advance.queue_cascade; this is what it does
    gatelock.enqueue(CASCADE, by='test', qdir=qdir, after=P.time.time() + C.debounce())
    return 'queued for swarm-promoted'


@pytest.fixture
def clock(monkeypatch):
    t = SimpleNamespace(now=NOW)
    monkeypatch.setattr(P.time, 'time', lambda: t.now)
    monkeypatch.setattr(A, 'queue_cascade', real_queue)
    return t


@pytest.fixture
def sites(tmp_path):
    f = tmp_path / 'deploy-sha'
    f.write_text('a' * 40)
    return {'ptw': ('host', str(f))}


def card(n, col, labels=()):
    return {'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': board.OPTION.get(col)},
            'content': {'number': n, 'headRefOid': 'h' * 40, 'labels': {'nodes': [{'name': x} for x in labels]}}}


def write_board(cards, at=NOW):
    boardcache.PATH.write_text(json.dumps({'at': at, 'prs': cards, 'issues': []}))


def daemon(sites=None):
    return P.Promoter(g={'gql': None, 'SITES': sites})


# -- 1. debounce -------------------------------------------------------------------------------

@pytest.mark.parametrize('set_to', [0, 15, 500])
def test_the_window_is_always_10_to_30_seconds(monkeypatch, set_to):
    monkeypatch.setattr(C, 'WINDOW', float(set_to))
    assert C.debounce() == min(30, max(10, set_to))


def test_the_real_queue_cascade_waits_for_the_window(monkeypatch, tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location('tangentswarm._advance_967', A.__file__)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # conftest replaced the function of the loaded module
    monkeypatch.setattr(mod.time, 'time', lambda: NOW)
    assert mod.queue_cascade(tmp_path / 'q').startswith('queued')
    (_, req), = gatelock.queued(tmp_path / 'q')
    assert req['argv'] == CASCADE and req['after'] == NOW + C.debounce()


def test_a_burst_of_events_makes_one_cascade_in_a_fixed_window(clock, monkeypatch):
    ran = []
    monkeypatch.setattr(gatelock, 'run_held', lambda argv: ran.append(clock.now) or A.RERUN.unlink() or 0)
    p = daemon()
    end = NOW + C.debounce()
    while clock.now < end:  # an event each second: a later one never moves the end
        A.flag_rerun(by='webhook')
        A.queue_cascade()
        assert p.drain() == []
        clock.now += 1
    clock.now = end
    assert [rc for _, rc in p.drain()] == [0] and ran == [end]
    clock.now += 100
    assert p.drain() == [] and len(ran) == 1


def test_an_event_during_a_cascade_makes_one_later_pass(clock, monkeypatch):
    ran = []

    def cascade(argv):
        A.RERUN.unlink()  # the pass takes the flag, then two events come
        ran.append(clock.now)
        if len(ran) == 1:
            for _ in range(2):
                A.flag_rerun(by='webhook')
                A.queue_cascade()
        return 0
    monkeypatch.setattr(gatelock, 'run_held', cascade)
    p = daemon()
    A.flag_rerun(by='webhook')
    A.queue_cascade()
    clock.now += C.debounce()
    p.drain()
    assert len(ran) == 1 and A.RERUN.exists()
    p.drain()
    assert len(ran) == 1  # it has its own window
    clock.now += C.debounce()
    p.drain()
    p.drain()
    assert len(ran) == 2 and not gatelock.queued()


def test_the_cli_queues_the_later_pass_and_runs_it_itself_when_it_cannot(tmp_path):
    flag, runs, out = tmp_path / 'rerun', [], []

    def body():
        runs.append(1)
        if len(runs) == 1:
            A.flag_rerun(flag)
    kw = dict(flag=flag, lock=tmp_path / 'lock', out=out.append, env={})
    assert A.run_locked(body, later=lambda: 'queued for swarm-promoted', **kw) == 0
    assert runs == [1] and flag.exists()
    runs.clear()
    assert A.run_locked(body, later=lambda: 'NOT queued (disk full)', **kw) == 0
    assert runs == [1, 1] and not flag.exists()


def test_two_kinds_of_cascade_request_make_one_run(clock, monkeypatch):
    """cascade_now (the rate limit is over) has its own queue file; the flag makes it one run."""
    ran = []
    monkeypatch.setattr(gatelock, 'run_held', lambda argv: ran.append(argv) or A.RERUN.unlink() or 0)
    p = daemon()
    p.cascade_now('the rate limit is over')
    p.queue_cascade('main moved')
    assert len(gatelock.queued()) == 2 and gatelock.queued(now=clock.now) == []
    clock.now += C.debounce()
    assert [rc for _, rc in p.drain()] == [0, 0] and len(ran) == 1


def test_the_loop_wakes_when_a_window_ends(clock, monkeypatch):
    monkeypatch.setattr(P, 'start_spool_thread', lambda p: None)
    monkeypatch.setattr(P, 'WATCH', False)
    looks = []

    class Stop(BaseException):
        pass

    class Fake:
        dry = True

        def once(self, retry=False):
            looks.append(clock.now)
            if len(looks) == 1:
                A.queue_cascade()
            if len(looks) == 3:
                raise Stop
            return 'idle'

    def sleep(s):
        clock.now += s
    poll = int(C.debounce()) * 3
    with pytest.raises(Stop):
        P.run(Fake(), poll=poll, sleep=sleep)
    assert C.debounce() <= looks[1] - NOW <= C.debounce() + 1
    assert looks[2] - looks[1] == poll  # the same request wakes it once


# -- 2. the skip -------------------------------------------------------------------------------

COLS = [board.AUTO_REVIEW, board.READY, board.HUMAN_REVIEW, board.STAGING, board.PRE_MERGE, board.MERGE_QUEUE]
FULL = 6
HR = ('human-review',)
STATE_MATRIX = [(f'{col} {name}', [card(i, col) for i in range(1, n + 1)])
                for col in COLS for name, n in (('empty', 0), ('partly full', 2), ('full', FULL))] + [
    ('Ready: unlabeled first', [card(1, board.READY), card(2, board.READY, HR)]),
    ('Ready: human-review first', [card(1, board.READY, HR), card(2, board.READY)]),
]


def recorded(sites, now=NOW):
    C.save(C.mark(sites, now=now))


@pytest.mark.parametrize('cell,cards', STATE_MATRIX, ids=[r[0] for r in STATE_MATRIX])
def test_a_quiet_cascade_is_skipped_only_while_the_board_is_the_same(clock, sites, monkeypatch, cell, cards):
    ran = []
    monkeypatch.setattr(gatelock, 'run_held', lambda argv: ran.append(argv) or 0)
    write_board(cards)
    recorded(sites)
    write_board(cards, at=NOW + 50)  # a sync that found nothing new
    p = daemon(sites)
    clock.now += 60
    A.flag_rerun(by='backstop', quiet=True)
    assert p.run_request(CASCADE) == 0 and ran == [] and not A.RERUN.exists()
    changes = [cards + [card(99, board.AUTO_REVIEW)]]
    if cards:
        changes += [cards[1:], [card(1, board.IN_PROGRESS)] + cards[1:],
                    [card(1, board.READY, ('fast-track',))] + cards[1:]]
    for changed in changes:
        ran.clear()
        write_board(changed)
        A.flag_rerun(by='backstop', quiet=True)
        assert p.run_request(CASCADE) == 0 and ran == [CASCADE]
        assert A.RERUN.exists()  # the child takes it
        A.RERUN.unlink()


@pytest.mark.parametrize('what', ['event', 'deploy', 'fallback', 'no record', 'bad record', 'clock went back',
                                  'no board', 'no sites', 'no events DB'])
def test_each_change_runs_the_quiet_cascade(clock, sites, tmp_path, monkeypatch, what):
    write_board([card(1, board.READY)])
    recorded(sites)
    assert C.changed(sites) is None
    if what == 'event':
        eventdb.log_event('move', source='board')
    elif what == 'deploy':
        (tmp_path / 'deploy-sha').write_text('b' * 40)
    elif what == 'fallback':
        clock.now += C.FALLBACK
    elif what == 'no record':
        C.clear()
    elif what == 'bad record':
        C.PATH.write_text('[]')
    elif what == 'clock went back':
        clock.now -= 5
    elif what == 'no board':
        boardcache.PATH.unlink()
        recorded(sites)
    elif what == 'no sites':
        sites = None
        recorded(sites)
    elif what == 'no events DB':
        def broken():
            raise OSError('no disk')
        monkeypatch.setattr(eventdb, 'store', broken)
    assert C.changed(sites)


def test_the_log_rows_of_a_cascade_are_no_change(clock, sites):
    write_board([])
    recorded(sites)
    for name in C.LOG_EVENTS:
        eventdb.log_event(name, source='cascade')
    assert C.changed(sites) is None


def test_a_real_request_is_never_skipped_or_replaced_by_a_quiet_one(clock, sites, monkeypatch):
    ran = []
    monkeypatch.setattr(gatelock, 'run_held', lambda argv: ran.append(argv) or 0)
    write_board([])
    recorded(sites)
    A.flag_rerun(by='local tests ended')
    A.flag_rerun(by='backstop', quiet=True)
    assert 'local tests' in A.RERUN.read_text()
    assert daemon(sites).run_request(CASCADE) == 0 and len(ran) == 1
    A.RERUN.unlink()
    A.flag_rerun(by='backstop', quiet=True)
    A.flag_rerun(by='Cancel')
    assert not A.RERUN.read_text().startswith(A.QUIET)


def test_a_request_during_the_look_is_kept(clock, sites, monkeypatch):
    write_board([])
    recorded(sites)
    real = C.changed
    monkeypatch.setattr(C, 'changed', lambda s, now=None: A.flag_rerun(by='webhook') or real(s, now))
    A.flag_rerun(by='backstop', quiet=True)
    assert C.skip(sites)
    assert 'webhook' in A.RERUN.read_text()


def test_a_look_that_fails_puts_the_flag_back_and_runs(clock, sites, monkeypatch):
    ran = []
    monkeypatch.setattr(gatelock, 'run_held', lambda argv: ran.append(argv) or 0)

    def boom(*a):
        raise RuntimeError('x')
    monkeypatch.setattr(C, 'changed', boom)
    A.flag_rerun(by='backstop', quiet=True)
    assert daemon(sites).run_request(CASCADE) == 0 and len(ran) == 1 and A.RERUN.exists()


def test_which_causes_are_quiet(clock, monkeypatch):
    """The place backstop is quiet. It is not quiet with an open worker job or with waiters (the
    two backstops share cascade_at: a skipped one would hold the waiters for ever), and a request
    for main or for a waiter is never quiet."""
    waits = []
    monkeypatch.setattr(P, 'waiters_due', lambda now=None: waits and waits[0] or None)
    monkeypatch.setattr(stagingplace, 'backstop', lambda: 'the Merging place holds #5')
    jobs = []
    monkeypatch.setattr(stagingplace, 'job_holders', lambda: jobs)
    p = daemon()

    def queued(why):
        A.RERUN.unlink(missing_ok=True)
        p.queue_cascade(why)
        return A.RERUN.read_text().startswith(A.QUIET)
    p.cascade_at = 0
    assert queued(p.cascade_due({}, False))
    waits.append('1 queued revive(s) wait')
    p.cascade_at = 0
    assert not queued(p.cascade_due({}, False))
    waits.clear()
    jobs.append({'pr': 5})
    p.cascade_at = 0
    assert not queued(p.cascade_due({}, False))
    p.last_main = 'x'
    assert not queued(p.cascade_due({}, True))
    assert not queued('1 queued revive(s) wait for the cascade')


# -- 3. a failed pass is not complete ----------------------------------------------------------

class FakeCascade:
    def __init__(self, sites, end=None, missed=()):
        self.g, self.end, self.missed = {'SITES': sites}, end, list(missed)

    def run(self):
        if isinstance(self.end, BaseException):
            raise self.end
        return self.end or 0


def test_only_a_complete_pass_is_recorded(clock, sites):
    write_board([])
    C.run_recorded(FakeCascade(sites))
    assert C.changed(sites) is None
    limit = RuntimeError('API rate limit exceeded')
    limit.reset = NOW + 600  # known: no gh call
    for bad in (FakeCascade(sites, limit), FakeCascade(sites, A.CascadeTimeout('budget')), FakeCascade(sites, 1),
                FakeCascade(sites, missed=['sweep: skipped: OSError'])):
        recorded(sites)  # the old record must not stay either
        try:
            C.run_recorded(bad)
        except Exception as e:
            assert e is bad.end
        assert not C.PATH.exists()
    limitq.note('o/r', 5, 'h', limit, now=clock.now)
    C.run_recorded(FakeCascade(sites))
    assert not C.PATH.exists()  # a promote that the limit skipped still waits


def test_a_change_during_the_pass_is_new_for_the_next_one(clock, sites):
    write_board([])
    c = FakeCascade(sites)
    c.run = lambda: eventdb.log_event('move', source='board') and 0 or 0
    C.run_recorded(c)
    assert C.changed(sites) == 'a new event came'


def test_a_failed_step_marks_the_real_cascade_incomplete(monkeypatch):
    from tangentswarm import sweep

    def boom(*a, **k):
        raise OSError('x')
    monkeypatch.setattr(sweep, 'run', boom)
    c = A.Cascade(g={'gql': None}, out=lambda line: None)
    c.sweep()
    assert len(c.missed) == 1


def test_a_failed_cascade_is_tried_again_and_not_skipped(clock, sites, monkeypatch):
    write_board([])
    rcs, ran = [gatelock.EXIT_BUSY, 0], []
    monkeypatch.setattr(gatelock, 'run_held', lambda argv: ran.append(argv) or rcs.pop(0))
    p = daemon(sites)
    A.flag_rerun(by='webhook')
    A.queue_cascade()
    clock.now += C.debounce()
    p.drain()
    (_, req), = gatelock.queued()
    assert req['tries'] == 1
    clock.now = req['after']
    p.drain()
    assert len(ran) == 2 and not gatelock.queued()


@pytest.mark.parametrize('end', [-9, subprocess.TimeoutExpired('x', 1)], ids=['killed', 'timeout'])
def test_a_cascade_that_was_cut_off_runs_again(clock, sites, monkeypatch, end):
    """The child took the rerun flag at its start; without the flag its retry does nothing."""
    ran = []

    def run_held(argv):
        A.RERUN.unlink()
        ran.append(argv)
        if len(ran) > 1:
            return 0
        if isinstance(end, Exception):
            raise end
        return end
    monkeypatch.setattr(gatelock, 'run_held', run_held)
    p = daemon(sites)
    A.flag_rerun(by='webhook')
    A.queue_cascade()
    clock.now += C.debounce()
    p.drain()
    (_, req), = gatelock.queued()
    clock.now = req['after']
    p.drain()
    assert len(ran) == 2 and not A.RERUN.exists() and not gatelock.queued()


# -- 4. one process for the board passes -------------------------------------------------------

def in_process(monkeypatch, one, die_at=None):
    """run_held as a child: `swarm-advance --batch DIR` runs advance.run_batch with one(args)."""
    procs = []

    def run_held(argv, timeout=1800):
        procs.append(argv[1:])
        if argv[1] != '--batch':
            return one(argv[1:])
        try:
            A.run_batch(argv[2], one=one)
        except KeyboardInterrupt:  # the child is killed
            return -9
        return 0
    monkeypatch.setattr(gatelock, 'run_held', run_held)
    return procs


@pytest.fixture
def round_(monkeypatch, clock):
    """One periodic round: the board passes and the Ready sweeps, on Project 4 and 6."""
    monkeypatch.setattr(P, 'BOARD_EVERY', 300)
    monkeypatch.setattr(readysweep, 'SWEEP_EVERY', 300)
    monkeypatch.setattr(readysweep, 'swept_boards', lambda: [SimpleNamespace(number=4), SimpleNamespace(number=6)])

    def go(p):
        p.board_passes()
        clock.now += 0.01
        p.ready_sweeps()
        clock.now += 0.01
        return [r['argv'][1:] for _, r in gatelock.queued()]
    return go


def test_a_round_of_board_passes_starts_one_process(round_, monkeypatch):
    seen = []
    procs = in_process(monkeypatch, lambda args: seen.append(args) or 0)
    p = daemon()
    want = round_(p)
    assert len(want) >= 3
    assert [rc for _, rc in p.drain()] == [0] * len(want)
    assert len(procs) == 1 and seen == want and not gatelock.queued()


@pytest.mark.parametrize('bad', [RuntimeError('board broke'), SystemExit(2)], ids=['error', 'exit'])
def test_one_board_that_fails_does_not_stop_the_others(round_, monkeypatch, bad):
    seen = []

    def one(args):
        seen.append(args)
        if len(seen) == 1:
            raise bad
        return 0
    in_process(monkeypatch, one)
    p = daemon()
    want = round_(p)
    rcs = [rc for _, rc in p.drain()]
    assert seen == want and rcs[0] > 0 and set(rcs[1:]) == {0}


def test_a_limited_board_and_a_dead_process_keep_each_retry(round_, monkeypatch, clock):
    """Board 1 meets a limit, board 2 ends, and the process dies in board 3: 1 and 3 (and what
    follows) are tried again, each alone; 2 is done."""
    seen = []

    def one(args):
        seen.append(args)
        if len(seen) == 1:
            return gatelock.EXIT_BUSY
        if len(seen) == 3:
            raise KeyboardInterrupt
        return 0
    procs = in_process(monkeypatch, one)
    p = daemon()
    want = round_(p)
    rcs = [rc for _, rc in p.drain()]
    assert rcs[:3] == [gatelock.EXIT_BUSY, 0, None] and len(procs) == 1
    left = [r for _, r in gatelock.queued()]
    assert sorted(r['argv'][1:] for r in left) == sorted(want[:1] + want[2:])
    clock.now = max(r['after'] for r in left)
    p.drain()
    assert len(procs) == 1 + len(left) and not any(a[0] == '--batch' for a in procs[1:])
    assert not gatelock.queued() and not gatelock.stale_claims()


def test_a_timeout_and_a_stop_lose_no_board(round_, monkeypatch):
    def late(argv, timeout=1800):
        raise subprocess.TimeoutExpired(argv, 1)
    monkeypatch.setattr(gatelock, 'run_held', late)
    p = daemon()
    want = round_(p)
    assert {rc for _, rc in p.drain()} == {None} and len(gatelock.queued()) == len(want)

    def stop(argv, timeout=1800):
        raise KeyboardInterrupt
    for path, _ in gatelock.queued():
        path.unlink()
    p.boards_at = p.ready_sweep_at = 0
    round_(p)
    monkeypatch.setattr(gatelock, 'run_held', stop)
    with pytest.raises(KeyboardInterrupt):
        p.drain()
    assert len(gatelock.queued()) == len(want)


def test_other_requests_keep_their_order_and_their_process(clock, monkeypatch):
    procs = in_process(monkeypatch, lambda args: 0)
    b = str(P.BIN / 'swarm-advance')
    for i, args in enumerate((['--promote-board', '6'], ['--ready-sweep', '4'], ['--minbot', '5'], ['--ready-sweep', '6'])):
        gatelock.enqueue([b, *args], now=clock.now + i / 10)
    clock.now += 1
    done = daemon().drain()
    assert [a[1:] for a, _ in done] == [['--promote-board', '6'], ['--ready-sweep', '4'], ['--minbot', '5'],
                                        ['--ready-sweep', '6']]
    assert [a[0] for a in procs] == ['--batch', '--minbot', '--ready-sweep']


def test_the_start_hold_keeps_one_process_for_each_board(round_, monkeypatch):
    """The wrapper reads its arguments for the hold: Project 6 passes through, Project 4 does not."""
    procs = in_process(monkeypatch, lambda args: 0)
    gatelock.START_HOLD.write_text('')
    p = daemon()
    want = round_(p)
    p.drain()
    assert procs == want


def test_a_batch_shares_one_gate_namespace_with_a_fresh_fetch(monkeypatch, tmp_path):
    loads, fetched = [], []
    monkeypatch.setattr(A, '_load_gate', lambda: loads.append(1) or {'_fetched': []})

    def one(args):
        g = A.hr_gate()
        fetched.append(list(g['_fetched']))
        g['_fetched'].append(1)
        return 0
    (tmp_path / gatelock.BATCH_IN).write_text(json.dumps([['a'], ['b'], ['c']]))
    assert A.run_batch(tmp_path, one=one) == 0
    assert len(loads) == 1 and fetched == [[], [], []]
    A.hr_gate()
    A.hr_gate()
    assert len(loads) == 3  # shared only inside a batch


# -- 5. one process listing --------------------------------------------------------------------

def test_a_look_at_many_panes_runs_one_ps(monkeypatch):
    calls = []

    def ps(argv):
        calls.append(argv)
        if '-e' in argv:
            return 'pts/1      11 Ss+  claude --x y\npts/2      22 Ss   -bash\n?          1 Ss   init\n'
        return ' 33 Ss+ codex\n'
    monkeypatch.setattr(agents, '_run', ps)
    look = agents.Listing()
    got = {}
    for tty in ('/dev/pts/1', '/dev/pts/2', '/dev/pts/3'):
        with look:
            got[tty] = [(pid, stat, args) for pid, stat, _, args in agents.foreground_processes(tty)]
    assert got == {'/dev/pts/1': [('11', 'Ss+', 'claude --x y')], '/dev/pts/2': [('22', 'Ss', '-bash')], '/dev/pts/3': []}
    assert len(calls) == 1
    assert agents.foreground_processes('/dev/pts/1')[0][0] == '33' and len(calls) == 2  # outside: read again


def test_the_fast_pass_looks_once_and_the_park_reads_again(monkeypatch, tmp_path):
    from tangentswarm import parking
    ps = []
    monkeypatch.setattr(agents, '_run', lambda argv: ps.append(argv) or '')

    class Ops:
        def procs(self):
            return {}

        def tmux(self, *a):
            return ''.join(f'{parking.SESSION}\tw{i}\t%{i}\t0\t1\t0\n' for i in range(5))

        def agent(self, pane):
            agents.foreground_processes('/dev/pts/' + pane[1:])
            return None, None
    ops = Ops()
    parking.fast_pass(ops=ops, sample=0, excludes=[])
    assert len(ps) == 1
    ops.agent('%1')
    assert len(ps) == 2 and '-t' in ps[1]
