"""tangentswarm #163, #165: checks that GitHub could not start. No network."""
import threading
import time

from tangentswarm import advance as A
from tangentswarm import startupfail as SF

H = 'a' * 40
REAL_HEAD_RUNS = SF.head_runs  # conftest replaces it with a fake in every test
URL = 'https://github.com/tangentcode/platform/actions/runs/101'


def run(wf, conclusion, at, rid, head=H, name=None):
    return {'id': rid, 'workflow_id': wf, 'name': name or f'wf{wf}', 'head_sha': head, 'status': 'completed',
            'conclusion': conclusion, 'created_at': at,
            'html_url': f'https://github.com/tangentcode/platform/actions/runs/{rid}'}


STUCK = [run(1, 'startup_failure', '2026-11-29T12:13:00Z', 101, name='Linux rs tests'),
         run(1, 'startup_failure', '2026-11-29T11:00:00Z', 100, name='Linux rs tests')]


def test_the_newest_run_of_each_workflow_decides():
    """Class 5: a late startup_failure is older than a run of the same workflow that started."""
    assert [w['id'] for w in SF.failed_to_start(STUCK, H)] == [101]
    started = STUCK + [run(1, 'success', '2026-11-29T13:00:00Z', 102)]
    assert SF.failed_to_start(started, H) == []
    other = STUCK + [run(2, 'success', '2026-11-29T13:00:00Z', 103)]  # another workflow: still stuck
    assert [w['id'] for w in SF.failed_to_start(other, H)] == [101]
    assert SF.failed_to_start([run(1, 'startup_failure', 'x', 104, head='b' * 40)], H) == []


def test_the_notice_names_the_pr_the_time_and_the_run():
    text = SF.notice('tangentcode/platform', 614, H, SF.failed_to_start(STUCK, H), STUCK)
    assert text.startswith(f'GitHub could not start the checks on tangentcode/platform#614 (head {H[:8]}) '
                           'since Nov 29 6:00 AM ET.')
    assert URL in text and 'a worker cannot fix it' in text and 'startup_failure' in text


def sender(ok=True):
    sent = []

    def send(text, key, pr=None):
        sent.append((text, key, pr))
        return ok, 'sent (test)'
    return sent, send


def test_one_notice_per_repo_pr_and_head():
    """Class 5: the same startup failure seen twice (a duplicate event, every pass) is one notice."""
    sent, send = sender()
    failed = SF.failed_to_start(STUCK, H)
    assert SF.tell_once('tangentcode/platform', 614, H, failed, STUCK, send=send).startswith('told Michal')
    assert 'already told' in SF.tell_once('tangentcode/platform', 614, H, failed, STUCK, send=send)
    assert len(sent) == 1 and sent[0][2] == 614
    SF.tell_once('tangentcode/platform', 614, 'b' * 40, failed, send=send)  # a new head: told again
    assert len(sent) == 2


def test_a_failed_send_is_not_recorded_and_is_tried_again():
    """Class 3: the key is marked only after a delivered notice."""
    sent, fail = sender(ok=False)
    failed = SF.failed_to_start(STUCK, H)
    assert 'not delivered' in SF.tell_once('tangentcode/platform', 614, H, failed, send=fail)
    sent2, ok = sender()
    assert SF.tell_once('tangentcode/platform', 614, H, failed, send=ok).startswith('told Michal')
    assert len(sent) == 1 and len(sent2) == 1


def test_the_same_pr_and_head_in_two_repos_are_two_notices():
    """Class 4: the key is qualified by repo."""
    sent, send = sender()
    failed = SF.failed_to_start(STUCK, H)
    SF.tell_once('tangentcode/platform', 7, H, failed, send=send)
    SF.tell_once('tangentcode/tangentswarm', 7, H, failed, send=send)
    assert len(sent) == 2 and sent[0][1] != sent[1][1]


def test_two_tellers_at_once_send_one_notice():
    """Class 2: the webhook and the cascade see the same head at once."""
    sent, gate = [], threading.Event()

    def slow(text, key, pr=None):
        gate.wait(1)
        sent.append(key)
        time.sleep(0.05)
        return True, 'sent (test)'
    failed = SF.failed_to_start(STUCK, H)
    ts = [threading.Thread(target=SF.tell_once, args=('tangentcode/platform', 614, H, failed),
                           kwargs={'send': slow}) for _ in range(2)]
    for t in ts:
        t.start()
    gate.set()
    for t in ts:
        t.join()
    assert len(sent) == 1


def test_the_minbot_check_never_passes_ci_that_did_not_start():
    """#165: no check runs at all (the runs never started) was CI green."""
    from tests.test_advance import codex_pr, receipt
    d = codex_pr(comments=[receipt(H)])
    assert A.minbot_check(d, H, runs=lambda h, r: [], wf_runs=lambda h, r: []) is None
    kind, why = A.minbot_check(d, H, runs=lambda h, r: [], wf_runs=lambda h, r: STUCK)
    assert kind == 'startup' and why.startswith('GitHub could not start the checks on this head')
    restarted = STUCK + [run(1, 'success', '2026-11-29T13:00:00Z', 102)]
    assert A.minbot_check(d, H, runs=lambda h, r: [], wf_runs=lambda h, r: restarted) is None


def test_the_run_read_takes_every_page(monkeypatch):
    """Codex on PR #295: with over 100 runs on a head, a startup failure can be on page 2."""
    import json
    import types
    from tangentswarm import proc
    calls = []
    pages = [{'workflow_runs': [run(2, 'success', '2026-11-29T13:00:00Z', 200 + k) for k in range(100)]},
             {'workflow_runs': STUCK}]

    def sh(*argv, **kw):
        calls.append(argv)
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(pages), stderr='')
    monkeypatch.setattr(proc, 'sh', sh)
    runs = REAL_HEAD_RUNS(H, 'tangentcode/platform')
    assert '--paginate' in calls[0] and '--slurp' in calls[0]
    assert len(runs) == 102 and [w['id'] for w in SF.failed_to_start(runs, H)] == [101]
