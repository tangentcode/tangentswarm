"""swarm-promoted: the refill daemon. tangentswarm #381: it moves no card (no fast path, no
re-gate, no pull); the Merging place does that. These tests cover its board read, the lock, the
cascade triggers and the deploy watch."""
import pytest

from tangentswarm import board, promoted as P

H5, H6 = '5' * 40, '6' * 40


def page(*items):
    from boardfake import answer
    return answer(list(items))


def item(n, opt, head, state='OPEN', repo=P.REPO):
    return {'id': f'I{n}', 'fieldValueByName': {'name': 'whatever', 'optionId': opt},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': state, 'headRefOid': head,
                        'repository': {'nameWithOwner': repo}}}


HR, ST = board.OPTION[board.HUMAN_REVIEW], board.OPTION[board.STAGING]


@pytest.fixture(autouse=True)
def routed_to_hr(monkeypatch):
    """Every Staging card here has the human-review label, merges cleanly with each Human
    Review PR (no git), and GitHub says it merges cleanly with main (tangentswarm #157)."""
    monkeypatch.setattr(board, 'item_human_review', lambda item: True)


@pytest.fixture(autouse=True)
def own_queue(tmp_path, monkeypatch):
    monkeypatch.setattr(P.gatelock, 'QUEUE_DIR', tmp_path / 'queue')
    return tmp_path / 'queue'


def test_read_columns_counts_open_prs_by_option_id_only():
    cols = P.read_columns(lambda q, **v: page(item(1, HR, 'a'), item(2, HR, 'b', state='MERGED'),
                                                 item(5, ST, H5), item(9, ST, 'z', repo='other/repo')))
    assert [p['number'] for p in cols[board.HUMAN_REVIEW]] == [1]
    assert [p['number'] for p in cols[board.STAGING]] == [5]


LOG = ("2026-11-13T19:00:00-05:00\tapply\t#5\t55555555\tPENDING\tfail=-\tcaller=x\n"
       "2026-11-13T19:00:00-05:00\tapply\t#6\t66666666\tBLOCKED\tfail=4\tcaller=x\n"
       "2026-11-13T19:00:00-05:00\tapply\t#7\t77777777\tPASS\tfail=-\tcaller=x\n"
       "2026-11-13T19:05:00-05:00\tapply\t#7\t77777777\tRELAY\tfail=9\tcaller=x\n")
GATED = P._when('2026-11-13T19:00:00-05:00')


def test_gate_times_take_the_latest_line_per_head():
    assert P.gate_times(LOG) == {('#5', '55555555'): GATED}
    assert P.gated_heads(LOG) == {('#5', '55555555')}


def test_staging_head_follows_the_shared_pick_order():
    """tangentswarm #35: the soonest milestone due date goes first, not hr-gate's queue order."""
    cols = {board.STAGING: [dict(number=5, head=H5, item='I5', due='2026-12-01', milestone='MVP'),
                            dict(number=6, head=H6, item='I6', due='2026-11-15', milestone='ptw 15')]}
    assert P.staging_head(cols, [{'pr': 5}, {'pr': 6}])['number'] == 6
    cols = {board.STAGING: [dict(number=5, head=H5, item='I5'), dict(number=6, head=H6, item='I6')]}
    assert P.staging_head(cols, [{'pr': 6}, {'pr': 5}])['number'] == 5  # no milestone: the lower number


def test_staging_order_puts_only_the_active_fast_track_first():
    st = [dict(number=5), dict(number=6), dict(number=7, closes=[488])]
    det = {6: {'closingIssuesReferences': {'nodes': [{'number': 490}]}}}
    q = [{'pr': 5}, {'pr': 6}, {'pr': 7}]
    assert [p['number'] for p in P.staging_order(st, det, q, active=490)] == [6, 5, 7]
    assert [p['number'] for p in P.staging_order(st, det, q, active=488)] == [7, 5, 6]
    assert [p['number'] for p in P.staging_order(st, det, q, active=None)] == [5, 6, 7]
    det = {6: {'closingIssuesReferences': {'nodes': [{'number': 490, 'repository': {'nameWithOwner': 'o/other'}}]}}}
    assert [p['number'] for p in P.staging_order(st, det, q, active=490)] == [5, 6, 7]  # another repo's 490


def test_read_columns_keeps_the_active_fast_track_current(tmp_path):
    from tangentswarm import board as B
    issue = {'id': 'X', 'fieldValueByName': {'optionId': B.OPTION[B.ACTIVE]},
             'content': {'__typename': 'Issue', 'number': 488, 'state': 'OPEN',
                         'repository': {'nameWithOwner': P.REPO}, 'labels': {'nodes': [{'name': 'fast-track'}]}}}
    P.read_columns(lambda q, **v: page(item(5, ST, H5), issue))
    assert B.active_fast_track() == 488


def note(kind, who, typ, when):
    key = 'createdAt' if kind == 'comments' else 'submittedAt'
    return {key: when, 'author': {'__typename': typ, 'login': who}}


def test_read_details_is_one_query_for_all_prs():
    qs = []
    out = P.read_details(lambda q: qs.append(q) or {'repository': {'p5': {'number': 5}, 'p6': None}}, [5, 6])
    assert out == {5: {'number': 5}} and len(qs) == 1 and 'p6: pullRequest(number:6)' in qs[0]


class Scratch:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ensure_main(self):
        return 'main'

    def ensure(self, *revs):
        pass


def detail(n, head, draft=False, base='main', body='Where to see: staging.', notes=()):
    return {'number': n, 'state': 'OPEN', 'headRefOid': head, 'isDraft': draft, 'baseRefName': base,
            'body': body, 'comments': {'nodes': list(notes)}, 'reviews': {'nodes': []}}


class G(dict):
    def __init__(self, tmp_path, details=None, queue=({'pr': 5},)):
        super().__init__()
        (tmp_path / 'hr.log').write_text(LOG)
        self.moves, self.logs = [], []
        details = details if details is not None else {5: detail(5, H5)}
        self.update(LOG=str(tmp_path / 'hr.log'), read_queue_file=lambda: list(queue),
                    gql=lambda q, **v: {'repository': {f'p{n}': d for n, d in details.items()}},
                    ScratchRepo=Scratch, stacked_base=lambda b: 3 if b.startswith('# STACKED') else None,
                    move=lambda i, c: self.moves.append((i, c)), log=lambda *a: self.logs.append(a))


COLS = {board.HUMAN_REVIEW: [dict(number=1, head='a', item='I1')],
        board.STAGING: [dict(number=5, head=H5, item='I5'), dict(number=6, head=H6, item='I6')]}


@pytest.fixture
def clean(monkeypatch):
    from tangentswarm import flow
    monkeypatch.setattr(flow, 'merge_commit', lambda s, a, b, m: f'{a}+{b}')


def test_once_busy_then_retry_skips_the_outer_read(tmp_path, monkeypatch):
    reads = []
    g = G(tmp_path)
    g['gql'] = lambda q, **v: reads.append(1) or page(item(1, HR, 'a'), item(5, ST, H5))
    p = P.Promoter(g=g)
    monkeypatch.setattr(p, 'side_work', lambda cols: ('m' * 40, True, []))  # main moved: a reason for the lock

    class Busy:
        def __enter__(self):
            raise P.gatelock.Busy('pending-promote --apply pid 7')

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(P.gatelock, 'gate_lock', lambda name: Busy())
    assert p.once() == 'busy' and len(reads) == 1
    assert p.once(retry=True) == 'busy' and len(reads) == 1


def test_once_idle_when_staging_is_empty(tmp_path):
    g = G(tmp_path)
    g['gql'] = lambda q, **v: page(item(1, HR, 'a'), item(2, HR, 'b'))
    assert P.Promoter(g=g).once() == 'idle'


def test_once_rechecks_staging_only_when_main_moves(tmp_path, monkeypatch):
    g = G(tmp_path)
    g['gql'] = lambda q, **v: page(item(1, HR, 'a'), item(2, HR, 'b'))
    p = P.Promoter(g=g)
    mains, passes = ['1' * 40], []
    monkeypatch.setattr(p, 'main_sha', lambda: mains[0])
    monkeypatch.setattr(p, 'main_pass', lambda cols, moved, main: passes.append(main))
    monkeypatch.setattr(P.gatelock, 'gate_lock', lambda name: P._null())
    assert p.once() == 'promoted' and passes == ['1' * 40]  # first sight of main
    assert p.once() == 'idle' and len(passes) == 1          # nothing in Staging, main unchanged
    mains[0] = '2' * 40
    assert p.once() == 'promoted' and passes[-1] == '2' * 40


def test_no_held_merge_main_retry_without_a_new_main(tmp_path, monkeypatch):
    """tangentswarm #101 (drop parking): the recheck never holds a Staging PR, so the daemon
    has no merge-main retry: with main unchanged it stays idle."""
    g = G(tmp_path)
    g['gql'] = lambda q, **v: page(item(1, HR, 'a'), item(2, HR, 'b'))
    p = P.Promoter(g=g)
    passes = []
    monkeypatch.setattr(p, 'main_sha', lambda: '1' * 40)
    monkeypatch.setattr(p, 'main_pass', lambda cols, moved, main: passes.append(main))
    monkeypatch.setattr(P.gatelock, 'gate_lock', lambda name: P._null())
    assert p.once() == 'promoted' and len(passes) == 1
    assert p.once() == 'idle' and len(passes) == 1
    assert not hasattr(p, 'main_retry_due')


def test_the_daemon_start_clears_the_retired_held_file(tmp_path, monkeypatch):
    """tangentswarm #101: held.json is retired. The daemon deletes it once at start and names
    the PRs it held; the next passes find each conflict again."""
    import json
    from tangentswarm import flow
    flow.HELD.write_text(json.dumps({'516': {'head': 'h' * 40, 'why': 'conflicts'}, '7': {}}))
    said = []
    monkeypatch.setattr(P, 'say', said.append)
    monkeypatch.setattr(P, 'Promoter', lambda dry_run=False: type('X', (), {'once': lambda self: 'idle'})())
    assert P.main(['--once']) == 0
    assert not flow.HELD.exists()
    assert any(l.startswith('parking retired: cleared held.json (#7, #516)') for l in said)
    assert flow.clear_held() == []  # no file: nothing to do


def test_main_sha_reads_ls_remote_and_survives_errors(tmp_path):
    import subprocess
    g = G(tmp_path)
    g['origin_url'] = lambda: 'url'
    g['sh'] = lambda *a, check=True: subprocess.CompletedProcess(a, 0, 'c' * 40 + '\trefs/heads/main\n', '')
    assert P.Promoter(g=g).main_sha() == 'c' * 40
    g['sh'] = lambda *a, check=True: subprocess.CompletedProcess(a, 128, '', 'fatal')
    assert P.Promoter(g=g).main_sha() is None


def test_once_drains_queued_requests_under_its_lock(tmp_path, monkeypatch, own_queue):
    g = G(tmp_path)
    g['gql'] = lambda q, **v: page(item(1, HR, 'a'), item(2, HR, 'b'))  # nothing else to do
    p = P.Promoter(g=g)
    monkeypatch.setattr(p, 'main_sha', lambda: None)
    order = []

    class L:
        def __enter__(self):
            order.append('lock')

        def __exit__(self, *a):
            order.append('unlock')
    monkeypatch.setattr(P.gatelock, 'gate_lock', lambda name: L())
    monkeypatch.setattr(P.gatelock, 'run_held', lambda argv: order.append(argv[-1]) or 0)
    assert p.once() == 'idle'
    P.gatelock.enqueue(['/b/hr-gate', '--apply', '9'], qdir=own_queue)
    assert p.once() == 'promoted' and order == ['lock', '9', 'unlock']
    assert P.gatelock.queued(own_queue) == []


def test_an_empty_human_review_queues_no_cascade_and_a_main_move_does(tmp_path):
    """tangentswarm #210: Human Review has no target (the old "Human Review dropped to 0"
    cascade is gone); a main move still queues one."""
    p = P.Promoter(g={}, dry_run=False)
    hr1 = {board.HUMAN_REVIEW: [{'number': 1}]}
    assert p.cascade_due(hr1, False, now=0) is None
    assert p.cascade_due({}, False, now=10) is None
    p.last_main = 'a' * 40
    assert p.cascade_due(hr1, True, now=30) == 'main moved'


def test_a_deploy_sha_change_with_pulls_in_flight_queues_the_cascade(tmp_path):
    """Michal 2026-11-15: the cascade checks a redeploy once and never waits, so the daemon
    starts the next cascade when a staging .deploy-sha changes. File reads only."""
    from tangentswarm import flow
    sites = {'work': 'a' * 40, 'ptw': 'o' * 40}
    p = P.Promoter(g={'served_all': lambda: [(k, f'{k}.example', v, None) for k, v in sites.items()]})
    assert p.deploy_due() is None  # no pull in flight
    flow.save_pull(dict(pr=9, head='9' * 40, work='a' * 40, started=0))
    assert p.deploy_due() is None  # the same .deploy-sha values as last time
    sites['ptw'] = 'a' * 40
    assert p.deploy_due() == 'a staging .deploy-sha changed (ptw aaaaaaaa) with pulls in flight (#9)'
    assert p.deploy_due() is None
    fresh = P.Promoter(g=p.g)  # a daemon restart: one look at once
    assert fresh.deploy_due() == 'pulls in flight (#9): first .deploy-sha check'


def test_the_spool_thread_serves_while_the_main_loop_is_busy(monkeypatch):
    """A drain under the lock can take minutes: worker requests must not wait for it."""
    import threading
    served = threading.Event()
    p = P.Promoter(g={}, dry_run=False)
    monkeypatch.setattr(p, 'each_second', served.set)
    stop = threading.Event()
    t = P.start_spool_thread(p, interval=0.01, stop=stop)
    try:
        assert served.wait(2)
    finally:
        stop.set()
        t.join(2)
    assert not t.is_alive()


def test_a_body_edit_that_removes_the_evidence_blocks_the_promotion():
    """Codex on PR #26: a body edit after the gate pass removed the screenshots, and the
    fast path still promoted the PR."""
    from tangentswarm import gatechecks, prbody
    ui = ['web/app.ts']
    ok = prbody.template(1).replace('<!-- ' + prbody.HINTS[prbody.STEPS] + ' -->', '1. Open /play.')
    assert gatechecks.body_problem(ui, ok + '\n![a](https://example.test/a.png)') is None
    assert gatechecks.body_problem(ui, ok) == 'no image in body (edited after the gate pass)'
    assert gatechecks.body_problem(['api/x.py'], ok) is None
    assert "'## Before'" in gatechecks.body_problem(['api/x.py'], 'no template')


def test_a_staging_deploy_lag_over_ten_minutes_wakes_swarmbot_once_per_work_sha(tmp_path):
    """tangentswarm #37: the deploy-lag exception wake that replaces the deleted tick's check."""
    import subprocess
    g = G(tmp_path)
    work = ['w' * 40]
    sites = [('work', 'work.example.test', 'w' * 40, None), ('ptw', 'ptw.example.test', 'o' * 40, None)]
    g.update(origin_url=lambda: 'url', served_all=lambda: list(sites),
             sh=lambda *a, check=True: subprocess.CompletedProcess(a, 0, work[0] + '\trefs/heads/work\n', ''))
    p = P.Promoter(g=g)
    wakes = []

    def wake(n, why, key=None, source=''):
        wakes.append((key, why))
        return 'woke swarmbot'
    assert p.deploy_lag(now=1000, wake=wake) == []                       # first sight of this work SHA
    assert p.deploy_lag(now=1030, wake=wake) == []                       # within LAG_EVERY: not checked
    assert p.deploy_lag(now=1000 + P.DEPLOY_LAG - 1, wake=wake) == []    # under 10 minutes
    lag = p.deploy_lag(now=1000 + P.DEPLOY_LAG + 60, wake=wake)
    assert [k for k, _, _ in lag] == ['ptw'] and wakes[0][0] == 'deploy-lag:' + 'w' * 40
    assert 'ptw.example.test (oooooooo)' in wakes[0][1] and 'work.example.test' not in wakes[0][1]
    assert p.deploy_lag(now=1000 + P.DEPLOY_LAG + 3600, wake=wake) == [] and len(wakes) == 1  # once per SHA
    sites[1] = ('ptw', 'ptw.example.test', 'w' * 40, None)                 # caught up
    assert p.deploy_lag(now=1000 + P.DEPLOY_LAG + 3700, wake=wake) == [] and len(wakes) == 1
    work[0] = 'x' * 40                                                   # a new work SHA starts its own clock
    assert p.deploy_lag(now=5000, wake=wake) == []


STAGING_CFG = '[staging]\nsites = { ceo = "ceo.example.test", ptw = "ptw.example.test" }\n'


def lag_promoter(tmp_path, sites):
    """(promoter, wakes, wake): origin work is w*40, first seen at 1000; sites: {key: served sha}."""
    import subprocess
    g, wakes = G(tmp_path), []
    g.update(origin_url=lambda: 'url',
             served_all=lambda: [(k, f'{k}.example.test', v, None) for k, v in sites.items()],
             sh=lambda *a, check=True: subprocess.CompletedProcess(a, 0, 'w' * 40 + '\trefs/heads/work\n', ''))
    p = P.Promoter(g=g)

    def wake(n, why, key=None, source=''):
        wakes.append(why)
        return 'woke swarmbot'
    assert p.deploy_lag(now=1000, wake=wake) == []
    return p, wakes, wake


def test_a_frozen_site_with_an_old_sha_does_not_wake_until_it_is_unfrozen(tmp_path, cfg):
    """tangentswarm #1055: test.ceomatic.com was frozen on purpose and woke swarmbot every 30 min."""
    cfg(STAGING_CFG + 'frozen_sites = ["ceo"]\n')
    p, wakes, wake = lag_promoter(tmp_path, {'ceo': 'o' * 40, 'ptw': 'w' * 40})
    late = 1000 + P.DEPLOY_LAG + P.LAG_EVERY
    assert p.deploy_lag(now=late, wake=wake) == [] and wakes == []
    cfg(STAGING_CFG)  # unfrozen: the same work SHA is checked again
    assert [k for k, _, _ in p.deploy_lag(now=late + P.LAG_EVERY, wake=wake)] == ['ceo']
    assert len(wakes) == 1 and 'ceo.example.test (oooooooo)' in wakes[0]


def test_an_unfrozen_site_still_wakes_and_only_it_is_named(tmp_path, cfg):
    cfg(STAGING_CFG + 'frozen_sites = ["ceo"]\n')
    p, wakes, wake = lag_promoter(tmp_path, {'ceo': 'o' * 40, 'ptw': 'p' * 40})
    assert [k for k, _, _ in p.deploy_lag(now=1000 + P.DEPLOY_LAG + P.LAG_EVERY, wake=wake)] == ['ptw']
    assert len(wakes) == 1 and 'ptw.example.test (pppppppp)' in wakes[0] and 'ceo' not in wakes[0]


def test_wake_exception_is_shared_and_deduped(monkeypatch):
    from tangentswarm import webhook as W
    posts = []
    t = [1_000_000.0]
    assert W.wake_exception(None, 'lag', key='k', now=lambda: t[0], post=posts.append, source='swarm-promoted') \
        == 'woke swarmbot: lag'
    assert W.wake_exception(None, 'lag', key='k', now=lambda: t[0] + 5, post=posts.append).startswith('exception already')
    assert posts[0]['source'] == 'swarm-promoted' and posts[0]['why'] == 'lag'



def _wakes(seen, base):
    from tangentswarm import webhook as W
    W.SEEN = seen
    for i in range(15):
        W.wake_exception(None, f'e{base + i}', key=f'k{base + i}', now=lambda: 1_000_000.0, post=lambda p: None)


def test_wake_state_is_safe_across_processes(tmp_path):
    """Codex on PR #41: swarm-webhook and swarm-promoted both write the wake state."""
    import json as _json
    import multiprocessing
    seen = tmp_path / 'seen.json'
    ctx = multiprocessing.get_context('fork')
    procs = [ctx.Process(target=_wakes, args=(seen, k * 100)) for k in range(4)]
    for pr_ in procs:
        pr_.start()
    for pr_ in procs:
        pr_.join(30)
        assert pr_.exitcode == 0
    st = _json.loads(seen.read_text())
    assert len(st['wake']) == 60  # every key recorded, none lost to a stale rewrite


# -- tangentswarm #67: fill Human Review until full, re-reading the board after each move ----

H8 = '8' * 40
LOG8 = LOG + "2026-11-13T19:00:00-05:00\tapply\t#8\t88888888\tPASS\tfail=-\tc\n"


def test_a_main_move_rechecks_the_ready_prs_already_on_staging(tmp_path, monkeypatch):
    """tangentswarm #210, Codex on PR #233 (a neighbor of the future-main finding): a Ready PR
    that passed Staging at its head is on staging, so a new main rechecks it like a Staging
    PR. A Ready PR with no gate pass at its head is not on staging and is not rechecked."""
    from tangentswarm import mainmerge
    g = G(tmp_path, details={})
    p = P.Promoter(g=g)
    seen = []
    monkeypatch.setattr(mainmerge, 'recheck', lambda staging, main, *a, **k: seen.append(
        [(q['number'], q.get('col')) for q in staging]) or [])
    monkeypatch.setattr(P, 'read_details', lambda gql, ns: {})
    cols = {board.STAGING: [dict(number=8, head='8' * 40, item='I8')],
            board.READY: [dict(number=5, head=H5, item='I5'), dict(number=6, head=H6, item='I6')]}
    p.main_pass(cols, [], 'm' * 40)
    assert seen == [[(8, None), (5, board.READY)]]  # #5 has a gate pass in LOG; #6 is BLOCKED
    assert mainmerge._col({'col': board.READY}) == 'Ready' and mainmerge._col({}) == 'Merging'



def test_the_daemon_read_serves_the_board_passes_of_other_processes(monkeypatch):
    """tangentswarm #1056: the kept answer of a platform board read is the same for both caches, and
    a field that only the other snapshot needs is no change of the cascade's cache (cascadegate)."""
    from tangentswarm import boardcache, boards, cascadegate
    it = item(5, ST, H5)
    it.update(updatedAt='2027-01-01T00:00:00Z', isArchived=False)
    it['content'].update(isDraft=False, mergeable='UNKNOWN', updatedAt='2027-01-01T00:00:00Z')
    P.read_columns(lambda q, **v: page(it))
    cols = boards.snapshot(lambda q, **v: pytest.fail('a second board read'), board.DEFAULT)
    assert [(p['number'], p['mergeable'], p['moved']) for p in cols[board.STAGING]] == [(5, 'UNKNOWN', '2027-01-01T00:00:00Z')]
    before = cascadegate.board_version()
    it.update(updatedAt='2027-01-01T00:05:00Z')
    it['content'].update(mergeable='MERGEABLE')
    boardcache.snapshot(lambda q, **v: page(it), max_age=0)
    assert cascadegate.board_version() == before
