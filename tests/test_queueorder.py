"""tangentswarm #781: the manual Merge Queue order and the Cancel request (tangentswarm.queueorder),
the local test run's cancel (localtests.cancel), and the modal's reader and writer
(web/server/merge_queue.py)."""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from tangentswarm import advance as A
from tangentswarm import localtests as L
from tangentswarm import queueorder as Q
from tangentswarm import stagingplace as S

ROOT = Path(__file__).resolve().parents[1]
H, H2 = 'a' * 40, 'b' * 40
R1, R2 = 'tangentcode/one', 'tangentcode/two'


# -- the file -------------------------------------------------------------------------------

def test_the_file_sits_next_to_the_place_record():
    assert Q.path().parent == S.PATH.parent and Q.path().name == 'place-order.json'


def test_no_file_is_no_order_and_no_cancel():
    assert Q.order_of(R1) == [] and Q.cancel_of(R1) is None


def test_set_order_keeps_distinct_numbers_in_order():
    assert Q.set_order(R1, [9, 4, 9, 7], by='site', now=50) == [9, 4, 7]
    assert Q.order_of(R1) == [9, 4, 7]
    assert Q.state(R1)['set_at'] == 50 and Q.state(R1)['set_by'] == 'site'


@pytest.mark.parametrize('bad', ['7', [0], [-1], ['7'], [True], [1.5], list(range(1, Q.MAX_ORDER + 2))])
def test_a_bad_order_is_refused_and_nothing_is_written(bad):
    with pytest.raises(ValueError):
        Q.set_order(R1, bad)
    assert not Q.path().exists()


@pytest.mark.parametrize('repo', ['', 'one', 'a/b/c', '../x', 'a b/c', '-x/y'])
def test_a_bad_repo_is_refused(repo):
    with pytest.raises(ValueError):
        Q.set_order(repo, [1])


def test_class_4_the_same_number_in_two_repos_does_not_collide():
    Q.set_order(R1, [5, 6])
    Q.set_order(R2, [6, 5])
    Q.request_cancel(R1, 5, H)
    assert Q.order_of(R1) == [5, 6] and Q.order_of(R2) == [6, 5]
    assert Q.cancel_of(R1)['pr'] == 5 and Q.cancel_of(R2) is None


def test_a_damaged_file_is_no_order_not_a_crash():
    Q.path().parent.mkdir(parents=True, exist_ok=True)
    Q.path().write_text('{"repos": {"tangentcode/one": {"order": ["x", 3]}}}')
    assert Q.order_of(R1) == []
    Q.path().write_text('not json')
    assert Q.order_of(R1) == [] and Q.cancel_of(R1) is None


# -- the lock (class 2) ---------------------------------------------------------------------

def test_class_2_two_writers_at_once_keep_both_writes():
    """Many threads write the order of one repo and a Cancel of another at once. Each
    read-modify-write holds the lock, so no write is lost."""
    errs = []

    def order(i):
        try:
            Q.set_order(R1, [i + 1])
        except Exception as e:  # pragma: no cover - shown by the assert
            errs.append(e)

    def cancel(i):
        try:
            Q.request_cancel(R2, i + 1, H)
        except Exception as e:  # pragma: no cover
            errs.append(e)
    ts = [threading.Thread(target=f, args=(i,)) for i in range(20) for f in (order, cancel)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs
    assert Q.order_of(R1) and Q.cancel_of(R2)  # neither writer lost the other's repo


def test_class_2_the_lock_is_held_across_the_read_and_the_write(monkeypatch):
    """A write of another process that waits for the lock lands after ours, never inside it."""
    seen = []
    real = Q._write

    def slow_write(d):
        seen.append('write')
        real(d)
    monkeypatch.setattr(Q, '_write', slow_write)
    with Q.locked():
        t = threading.Thread(target=lambda: Q.set_order(R1, [2]))
        t.start()
        t.join(0.3)
        assert t.is_alive() and seen == []   # the other writer waits for the lock
        Q._write({'repos': {R1: {'order': [1]}}})
    t.join()
    assert Q.order_of(R1) == [2]


# -- Cancel requests (classes 1, 3, 5) --------------------------------------------------------

@pytest.mark.parametrize('pr, head', [(0, H), (-1, H), ('5', H), (5, 'xyz'), (5, ''), (5, None)])
def test_a_bad_cancel_is_refused(pr, head):
    with pytest.raises(ValueError):
        Q.request_cancel(R1, pr, head)
    assert Q.cancel_of(R1) is None


def test_class_5_drop_keeps_a_newer_request():
    old = Q.request_cancel(R1, 5, H, now=10)
    new = Q.request_cancel(R1, 6, H2, now=20)
    assert Q.drop_cancel(R1, old) is False and Q.cancel_of(R1) == new
    assert Q.drop_cancel(R1, new) is True and Q.cancel_of(R1) is None


def test_class_1_finish_cancel_arranges_the_order_as_it_is_under_the_lock():
    """A reorder that came after the place read the order is the one the arrange sees."""
    req = Q.request_cancel(R1, 5, H)
    Q.set_order(R1, [8, 7])   # Michal reorders while the place works
    got = Q.finish_cancel(R1, req, lambda now: [x for x in now if x != 5] + [5])
    assert got == [8, 7, 5] and Q.order_of(R1) == [8, 7, 5] and Q.cancel_of(R1) is None


def test_class_5_finish_cancel_of_an_old_request_keeps_the_new_one():
    old = Q.request_cancel(R1, 5, H, now=10)
    new = Q.request_cancel(R1, 6, H2, now=20)
    assert Q.finish_cancel(R1, old, lambda now: [5]) is None
    assert Q.cancel_of(R1) == new and Q.order_of(R1) == [5]


def test_prune_drops_only_the_numbers_that_wait_no_more():
    Q.set_order(R1, [4, 5, 6])
    assert Q.prune(R1, {'5': {}, '6': {}}) == [4]
    assert Q.order_of(R1) == [5, 6]


def test_prune_with_nothing_to_drop_does_not_write():
    Q.set_order(R1, [5])
    before = Q.path().stat().st_mtime_ns
    assert Q.prune(R1, ['5', '9']) == []
    assert Q.path().stat().st_mtime_ns == before


# -- localtests.cancel ------------------------------------------------------------------------

def running(repo='tangentcode/platform', head=H, pid=None, tag='T1'):
    st = {'repo': repo, 'pr': 5, 'head': head, 'status': 'running', 'pid': pid, 'started': 100,
          'run_tag': tag, 'groups': [], 'current_group': 'pytest'}
    L.repo_dir(repo).mkdir(parents=True, exist_ok=True)
    L.write_state(repo, head, st)
    return st


def test_cancel_stops_a_running_run_and_the_next_entry_starts_a_new_one(monkeypatch):
    killed = []
    monkeypatch.setattr(L, '_pid_alive', lambda pid: True)
    monkeypatch.setattr(L.os, 'getpgid', lambda pid: pid)
    monkeypatch.setattr(L, 'end_run', lambda tag: killed.append(('tag', tag)) or ([], []))
    running(pid=4242)
    st = L.cancel('tangentcode/platform', H, why='#5 canceled', kill=lambda pg, sig: killed.append(('pg', pg)),
                  now=500)
    assert st['status'] == L.CANCELED and st['finished'] == 500 and '#5 canceled' in st['error']
    assert killed == [('pg', 4242), ('tag', 'T1')]
    # a canceled run is no verdict: never a failure of the PR; the next entry starts a new run
    assert L.verdict('tangentcode/platform', H)[0] == 'missing'


@pytest.mark.parametrize('status', ['pass', 'fail', 'error'])
def test_cancel_leaves_a_finished_run_alone(status):
    st = dict(running(), status=status)
    L.write_state('tangentcode/platform', H, st)
    assert L.cancel('tangentcode/platform', H) is None
    assert L.read_state('tangentcode/platform', H)['status'] == status


def test_cancel_with_no_record_does_nothing():
    assert L.cancel('tangentcode/platform', H) is None


# -- web/server/merge_queue.py ----------------------------------------------------------------

def mq(*args):
    sys.path.insert(0, str(ROOT / 'web' / 'server'))
    try:
        import merge_queue
    finally:
        sys.path.pop(0)
    return merge_queue


def run_mq(capsys, *argv):
    m = mq()
    assert m.main(list(argv)) == 0
    return json.loads(capsys.readouterr().out)


def test_read_shows_staging_and_the_queue_in_merge_order(capsys):
    S.save({'current': {'pr': 4, 'head': H, 'step': 'tests', 'started': 90, 'changed': 95, 'note': 'n'},
            'waiting': {'5': {'head': H, 'since': 30}, '6': {'head': H2, 'since': 10},
                        '7': {'head': H, 'since': 20, 'canceled': 20}}})
    Q.set_order(A.REPO, [7])
    out = run_mq(capsys, 'read')
    assert out['ok'] and len(out['places']) == 1
    p = out['places'][0]
    assert p['repo'] == A.REPO and p['current']['pr'] == 4 and p['current']['step'] == 'tests'
    assert [w['pr'] for w in p['waiting']] == [7, 6, 5]   # manual first, then first come first served
    assert p['waiting'][0]['manual'] and p['waiting'][0]['canceled'] == 20 and p['manual']


def test_order_names_only_waiting_prs(capsys):
    S.save({'current': None, 'waiting': {'5': {'head': H, 'since': 1}, '6': {'head': H, 'since': 2}}})
    assert run_mq(capsys, 'order', A.REPO, '6,5', 'site') == {'ok': True, 'repo': A.REPO, 'order': [6, 5]}
    out = run_mq(capsys, 'order', A.REPO, '6,9', 'site')   # class 1: #9 left the queue
    assert out['ok'] is False and out['status'] == 409 and '#9' in out['error']
    assert Q.order_of(A.REPO) == [6, 5]


def test_order_of_a_repo_with_no_place_is_404(capsys):
    out = run_mq(capsys, 'order', 'tangentcode/nowhere', '5', 'site')
    assert out['ok'] is False and out['status'] == 404 and Q.order_of('tangentcode/nowhere') == []


def test_cancel_names_the_pr_in_staging_on_its_head(capsys, monkeypatch):
    queued = []
    monkeypatch.setattr(A, 'flag_rerun', lambda by='': queued.append(('flag', by)))
    monkeypatch.setattr(A, 'queue_cascade', lambda: queued.append('cascade') or 'queued')
    S.save({'current': {'pr': 4, 'head': H, 'step': 'tests'}, 'waiting': {}})
    out = run_mq(capsys, 'cancel', A.REPO, '4', H2, 'site')   # class 1: an old head
    assert out['ok'] is False and out['status'] == 409 and Q.cancel_of(A.REPO) is None and not queued
    out = run_mq(capsys, 'cancel', A.REPO, '4', H, 'site')
    assert out['ok'] and Q.cancel_of(A.REPO)['pr'] == 4 and queued[-1] == 'cascade'


def test_a_bad_argv_is_a_400(capsys):
    assert run_mq(capsys, 'order', A.REPO)['status'] == 400
    assert run_mq(capsys, 'order', A.REPO, 'x,y', 'site')['status'] == 400


def test_the_script_runs_as_the_server_runs_it(tmp_path):
    """merge_queue.py read as a child process (the Node server spawns it with no shell)."""
    env = dict(os.environ, SWARM_PLACE_STATE=str(tmp_path / 'child' / 'place.json'),
               SWARM_BOARD_SNAPSHOT=str(tmp_path / 'child' / 'snap.json'), TANGENTSWARM_SRC=str(ROOT))
    r = subprocess.run([sys.executable, str(ROOT / 'web' / 'server' / 'merge_queue.py'), 'read'],
                       env=env, capture_output=True, text=True, timeout=60)
    out = json.loads(r.stdout)
    assert out['ok'] and out['places'][0]['current'] is None and out['places'][0]['waiting'] == []


# -- the runner does not write over a canceled run or a newer run (class 5) --------------------

def test_a_runner_canceled_while_it_runs_keeps_the_canceled_record(monkeypatch, tmp_path):
    from test_localtests import PTW, Group, fake_runner
    monkeypatch.setattr(L, '_pid_alive', lambda pid: False)   # nothing real to kill
    wt = tmp_path / 'wt'
    wt.mkdir()

    def prepare(repo, head, branch, log):
        assert L.cancel(PTW, H, why='test') is not None   # Cancel lands while the runner prepares
        return wt
    fake_runner(monkeypatch, tmp_path, [Group('vitest', ['true'])], prepare=prepare)
    L.run_once(PTW, 7, H)
    st = L.read_state(PTW, H)
    assert st['status'] == L.CANCELED and L.verdict(PTW, H)[0] == 'missing'


def test_a_runner_of_a_run_canceled_before_it_began_does_not_run(monkeypatch, tmp_path):
    from test_localtests import PTW, Group, fake_runner
    ran = []
    fake_runner(monkeypatch, tmp_path, [Group('vitest', ['true'])],
                prepare=lambda *a: ran.append(a) or tmp_path)
    L.repo_dir(PTW).mkdir(parents=True, exist_ok=True)
    L.write_state(PTW, H, {'repo': PTW, 'head': H, 'status': L.CANCELED, 'started': 1})
    assert L.run_once(PTW, 7, H) == 1
    assert ran == [] and L.read_state(PTW, H)['status'] == L.CANCELED


def test_an_old_runner_does_not_write_over_a_newer_run(monkeypatch, tmp_path):
    from test_localtests import PTW, Group, fake_runner
    wt = tmp_path / 'wt'
    wt.mkdir()

    def prepare(repo, head, branch, log):  # a new entry started a new run of the head
        L.write_state(PTW, H, {'repo': PTW, 'head': H, 'status': 'running', 'run_tag': 'NEW', 'started': 9})
        return wt
    fake_runner(monkeypatch, tmp_path, [Group('vitest', ['true'])], prepare=prepare)
    L.run_once(PTW, 7, H)
    st = L.read_state(PTW, H)
    assert st['run_tag'] == 'NEW' and st['status'] == 'running'


def test_read_takes_titles_and_labels_from_the_snapshot_items(capsys, monkeypatch):
    """Codex P2 on PR #784: a snapshot entry is a project item; the PR is its content. Titles,
    the fast-track and human-review marks and the fast-track order come from it. A PR of another
    repo with the same number is not used (class 4)."""
    from tangentswarm import boardcache
    snap = boardcache.PATH
    snap.parent.mkdir(parents=True, exist_ok=True)

    def item(n, title, labels=(), repo=A.REPO, closes=()):
        return {'id': f'I{n}', 'fieldValueByName': {'name': 'Merge Queue'},
                'content': {'number': n, 'title': title, 'repository': {'nameWithOwner': repo},
                            'labels': {'nodes': [{'name': x} for x in labels]},
                            'closingIssuesReferences': {'nodes': [{'number': 90, 'labels': {'nodes': [{'name': x} for x in closes]}}]}}}
    snap.write_text(json.dumps({'prs': [item(5, 'five'), item(6, 'six', labels=['fast-track']),
                                        item(7, 'seven', closes=[S.LABEL]),
                                        item(5, 'other repo', repo='tangentcode/other')],
                                'issues': []}))
    S.save({'current': {'pr': 7, 'head': H, 'step': 'tests'},
            'waiting': {'5': {'head': H, 'since': 10}, '6': {'head': H, 'since': 20}}})
    p = run_mq(capsys, 'read')['places'][0]
    assert p['current']['title'] == 'seven'
    assert [(w['pr'], w['title'], w['fast_track']) for w in p['waiting']] == [(6, 'six', True), (5, 'five', False)]


def test_read_with_a_legacy_bare_snapshot_node(capsys):
    from tangentswarm import boardcache
    boardcache.PATH.parent.mkdir(parents=True, exist_ok=True)
    boardcache.PATH.write_text(json.dumps({'prs': [{'number': 5, 'title': 'five', 'repository': {'nameWithOwner': A.REPO},
                                                    'labels': {'nodes': [{'name': S.LABEL}]}}, None, {'content': None}],
                                           'issues': []}))
    S.save({'current': None, 'waiting': {'5': {'head': H, 'since': 10}}})
    w = run_mq(capsys, 'read')['places'][0]['waiting'][0]
    assert w['title'] == 'five' and w['human_review'] is True
