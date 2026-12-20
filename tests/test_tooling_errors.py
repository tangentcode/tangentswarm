"""tangentswarm #205: a gh call or hr-gate child that times out is killed and reaped with its
whole process group; a timeout or a truncated `gh api --paginate` reply is retried with a
backoff and is never reported as a CI failure; a bot is woken only after repeated tooling
errors, in one combined report."""
import json
import os
import subprocess
import threading
import time

import pytest

from tangentswarm import advance, hookgate, proc, replayq, webhook as W

REAL_CHECK_RUNS = advance.check_runs  # conftest fakes it in every test; this is the real one


# -- kill and reap the whole process group -------------------------------------------------

def _gone(pid, wait=5.0):
    """True when pid has exited (gone, or a zombie that init will reap)."""
    end = time.time() + wait
    while time.time() < end:
        try:
            with open(f'/proc/{pid}/stat') as f:
                if f.read().split(') ', 1)[1].startswith('Z'):
                    return True
        except (FileNotFoundError, ProcessLookupError):  # ESRCH: reaped while it was read
            return True
        time.sleep(0.05)
    return False


# The child starts a grandchild (the paginate reader of gh, in the #736 incident), prints its
# pid and hangs. subprocess.run(timeout=1) kills the child only: the grandchild lives on.
HANG = ['sh', '-c', 'sleep 300 & echo $!; sleep 300']


def _grandchild_pid(out):
    return int((out or '').split()[0])


def test_plain_subprocess_run_leaves_the_grandchild_running():
    """The bug, shown with the old call: subprocess.run does not kill the group (it also
    waits on the pipe the grandchild holds, so the read has to be cut short here)."""
    p = subprocess.Popen(HANG, stdout=subprocess.PIPE, text=True, start_new_session=True)
    pid = int(p.stdout.readline())
    p.kill()  # what subprocess.run does on a timeout
    p.wait()
    try:
        assert not _gone(pid, wait=0.5)
    finally:
        os.killpg(p.pid, 9)  # the test's own cleanup: the rest of the group
        p.stdout.close()


def test_a_timeout_kills_and_reaps_the_whole_group():
    with pytest.raises(subprocess.TimeoutExpired) as ei:
        proc.run_group(HANG, capture_output=True, text=True, timeout=1)
    assert _gone(_grandchild_pid(ei.value.output))


def test_sh_on_a_timeout_returns_124_and_leaves_no_process(capsys):
    seen = {}

    def run(a, **k):
        try:
            return proc.run_group(a, **k)
        except subprocess.TimeoutExpired as e:
            seen['out'] = e.output
            raise
    r = proc.sh(*HANG, check=False, timeout=1, who='swarm-advance', run=run)
    assert r.returncode == proc.TIMED_OUT
    assert _gone(_grandchild_pid(seen['out']))


def test_sh_uses_the_group_runner_by_default():
    assert proc.sh.__kwdefaults__['run'] is proc.run_group
    r = proc.sh('sh', '-c', 'echo hi; exit 3', check=False)
    assert (r.returncode, r.stdout) == (3, 'hi\n')


def test_run_group_is_a_drop_in_for_input_and_check():
    r = proc.run_group(['cat'], input='abc', capture_output=True, text=True, timeout=5)
    assert r.stdout == 'abc' and r.returncode == 0
    with pytest.raises(subprocess.CalledProcessError):
        proc.run_group(['false'], check=True, timeout=5)


def test_the_hr_gate_namespace_is_hardened(tmp_path):
    """The live ~/bin/hr-gate has its own sh() on subprocess.run. The namespace the webhook
    loads gets run_group in its place, so the #736 timeout kills the whole group."""
    import runpy
    f = tmp_path / 'hr-gate'
    f.write_text('import subprocess\n'
                 'def sh(*a, timeout=1):\n'
                 '    return subprocess.run(a, capture_output=True, text=True, timeout=timeout)\n')
    g = proc.harden(runpy.run_path(str(f), run_name='swarm_advance'))
    with pytest.raises(subprocess.TimeoutExpired) as ei:
        g['sh'](*HANG)
    assert _gone(_grandchild_pid(ei.value.output))
    assert g['sh']('true').returncode == 0
    assert subprocess.run is not proc.run_group  # only that namespace changed


def test_advance_hr_gate_hardens_what_it_loads(monkeypatch, tmp_path):
    f = tmp_path / 'hr-gate'
    f.write_text('import subprocess\ndef sh(*a):\n    return subprocess.run(a)\n')
    from tangentswarm import promoted
    monkeypatch.setattr(promoted, 'BIN', tmp_path)
    g = advance.hr_gate()
    assert g['sh'].__globals__['subprocess'].run is proc.run_group


# -- transient errors and the read backoff ---------------------------------------------------

@pytest.mark.parametrize('e', [
    subprocess.TimeoutExpired(['gh'], 120),
    RuntimeError('hr-gate: timed out after 120s: gh api repos/x/pulls/736/comments --paginate'),
    RuntimeError('check runs of c0788a01: unexpected end of JSON input'),
    json.JSONDecodeError('Expecting value', '[{"a":', 6),
    RuntimeError('gh api repos/tangentcode/platform/pulls/1188 --jq ...: gh: HTTP 503'),  # #751
    RuntimeError('ci on #640: gh: HTTP 502'),
    RuntimeError('could not mint installation token: HTTP 502'),
    RuntimeError('gh: HTTP 500: Internal Server Error'),
    RuntimeError('gh: HTTP 504: Gateway Timeout'),
    RuntimeError('502 Bad Gateway'),
    RuntimeError('503 Service Unavailable'),
    RuntimeError('gh: Server Error'),
])
def test_timeouts_and_truncated_replies_are_transient(e):
    assert proc.transient(e)


@pytest.mark.parametrize('e', [
    RuntimeError('gh api ...: HTTP 404: Not Found'),
    RuntimeError('CI is not green: "Linux mna tests" failure on this head'),
    KeyError('headRefOid'),
    RuntimeError('gh: HTTP 501: Not Implemented'),
    RuntimeError('gh: HTTP 422: Validation Failed'),
    RuntimeError('gh: HTTP 5031'),
])
def test_other_errors_are_not_transient(e):
    assert not proc.transient(e)


class Replies:
    """A fake run for proc.sh: one reply per call (a CompletedProcess or an exception)."""
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), 0

    def __call__(self, a, **k):
        self.calls += 1
        r = self.replies.pop(0)
        if isinstance(r, BaseException):
            raise r
        rc, out, err = r
        return subprocess.CompletedProcess(a, rc, out, err)


def test_a_timeout_then_a_truncated_page_is_read_again_with_the_backoff():
    run = Replies(subprocess.TimeoutExpired(['gh'], 120),
                  (1, '[{"check_runs": [', 'unexpected end of JSON input'),
                  (0, '[{"check_runs": [{"name": "t"}]}]', ''))
    waits = []
    got = proc.read_json('gh', 'api', '--paginate', 'x', run=run, sleep=waits.append, backoff=(5, 20))
    assert got == [{'check_runs': [{'name': 't'}]}]
    assert waits == [5, 20] and run.calls == 3


def test_bad_json_with_exit_0_is_retried_too():
    run = Replies((0, '[{"workflow_runs": [', ''), (0, '[]', ''))
    assert proc.read_json('gh', 'api', 'x', run=run, sleep=lambda s: None, backoff=(1,)) == []


def test_after_the_last_try_the_error_is_raised_as_a_tooling_error():
    run = Replies(*[subprocess.TimeoutExpired(['gh'], 120)] * 3)
    with pytest.raises(RuntimeError) as ei:
        proc.read_json('gh', 'api', 'x', run=run, sleep=lambda s: None, backoff=(1, 1))
    assert proc.transient(ei.value) and run.calls == 3


def test_a_5xx_read_is_read_again_with_the_backoff():
    """tangentswarm #751: a GitHub 5xx on a read is tried again, not raised at once."""
    run = Replies((1, '', 'gh: HTTP 503'), (1, '', 'HTTP 502: Bad Gateway'), (0, '{"number": 1188}', ''))
    waits = []
    assert proc.read_json('gh', 'api', 'x', run=run, sleep=waits.append, backoff=(5, 20)) == {'number': 1188}
    assert waits == [5, 20] and run.calls == 3


def test_a_real_error_is_not_retried():
    run = Replies((1, '', 'HTTP 404: Not Found'))
    with pytest.raises(RuntimeError, match='404'):
        proc.read_json('gh', 'api', 'x', run=run, sleep=lambda s: pytest.fail('no retry'))
    assert run.calls == 1


def test_check_runs_reads_again_after_a_truncated_page(monkeypatch):
    monkeypatch.setattr(advance, 'check_runs', REAL_CHECK_RUNS)
    run = Replies((1, '', 'unexpected end of JSON input'),
                  (0, '[{"check_runs": [{"name": "a", "status": "completed", "conclusion": "success"}]}]', ''),
                  (0, '[{"workflow_runs": []}]', ''))  # tangentswarm #257: the event read
    real = proc.sh
    monkeypatch.setattr(proc, 'sh', lambda *a, **k: real(*a, **{**k, 'run': run}))
    monkeypatch.setattr(proc, 'READ_BACKOFF', (0,))
    assert advance.check_runs('abc12345', 'tangentcode/platform') == [
        {'name': 'a', 'status': 'completed', 'conclusion': 'success', 'event': None,
         'run_id': None, 'run_attempt': None}]  # tangentswarm #429: the workflow run, none here
    assert run.calls == 3


def test_check_runs_reads_the_workflow_runs_again_after_a_truncated_page(monkeypatch):
    """tangentswarm #257: the second read (the workflow run events) retries the same way."""
    monkeypatch.setattr(advance, 'check_runs', REAL_CHECK_RUNS)
    run = Replies((0, '[{"check_runs": [{"name": "a", "status": "completed", "conclusion": "success",'
                      ' "check_suite": {"id": 9}}]}]', ''),
                  (1, '', 'unexpected end of JSON input'),
                  (0, '[{"workflow_runs": [{"check_suite_id": 9, "event": "pull_request"}]}]', ''))
    real = proc.sh
    monkeypatch.setattr(proc, 'sh', lambda *a, **k: real(*a, **{**k, 'run': run}))
    monkeypatch.setattr(proc, 'READ_BACKOFF', (0,))
    assert [c['event'] for c in advance.check_runs('abc12345', 'tangentcode/platform')] == ['pull_request']
    assert run.calls == 3


def test_hookgate_gh_retries_a_timeout(monkeypatch):
    calls = []

    def run(a, **k):
        calls.append(a)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(a, 120)
        return subprocess.CompletedProcess(a, 0, '{"ok": 1}', '')
    monkeypatch.setattr(proc, 'run_group', run)
    waits = []
    assert hookgate.gh('api', 'rate_limit', sleep=waits.append) == '{"ok": 1}'
    assert len(calls) == 2 and waits == [proc.READ_BACKOFF[0]]


# -- the webhook: no CI failure, hold for replay, one combined wake --------------------------

class World:
    def __init__(self):
        self.fail = None   # the exception each 'ci' action raises (None: it runs)
        self.ran, self.wakes = [], []


WAKES = 3  # the threshold these tests set (SWARM_WEBHOOK_TOOL_WAKE_AFTER is a knob: AGENTS.md)


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(W, 'TOOL_WAKE_AFTER', WAKES)
    w = World()
    monkeypatch.setattr(W, 'classify', lambda event, p, poke=True: [
        W.Action(k, p.get('n', 1), f'test {k}', {'d': p.get('d'), 'repo': p.get('repo'), 'node': p.get('node'),
                                              'board': p.get('board')}) for k in p.get('acts', [])])
    from tangentswarm import boardcache
    monkeypatch.setattr(boardcache, 'apply_event', lambda event, p: None)

    class Ex(W.Executor):
        def __init__(self):
            super().__init__(wake_post=lambda payload: w.wakes.append(payload))

        def do_ci(self, a):
            if w.fail is not None:
                raise w.fail
            w.ran.append((a.args['d'], a.kind))
            self.note('ci done')
    w.Ex = Ex
    return w


TIMEOUT = RuntimeError('hr-gate: timed out after 120s: gh api repos/tangentcode/platform/pulls/736/comments --paginate')
TRUNC = RuntimeError('check runs of c0788a01: unexpected end of JSON input')


def deliver(w, d, n=736, repo=None):
    W.enqueue('check_suite', d, {'d': d, 'acts': ['ci'], 'n': n, 'repo': repo})
    W.drain(w.Ex)


def later():
    return time.time() + W.TOOL_RETRY + replayq.GRACE + 1


def _wake_text(w):
    return json.dumps(w.wakes)


def test_a_timeout_is_held_for_replay_and_wakes_no_one(world):
    world.fail = TIMEOUT
    deliver(world, 'd1')
    assert world.wakes == []
    [p] = replayq.entries()
    assert replayq.read(p)['delivery'] == 'd1'
    rows = W.eventdb.store().rows("delivery='d1' AND stage='handled'")
    assert f'tooling error 1 of {WAKES}, not a CI failure' in rows[0]['notes']
    assert not rows[0]['error'] and 'CI failed' not in rows[0]['notes']


def test_the_replay_runs_the_action_once_tooling_works_again(world):
    world.fail = TRUNC
    deliver(world, 'd1')
    world.fail = None
    W.replay_pending(world.Ex, now=later)
    assert world.ran == [('d1', 'ci')] and replayq.entries() == [] and world.wakes == []
    assert not W._seen().get('tooling')  # the success cleared the count


def test_repeated_tooling_errors_wake_once_with_one_combined_report(world):
    world.fail = TIMEOUT
    deliver(world, 'd1')
    world.fail = TRUNC
    W.replay_pending(world.Ex, now=later)  # 2 of 3: held again
    assert world.wakes == [] and len(replayq.entries()) == 1
    world.fail = TIMEOUT
    W.replay_pending(world.Ex, now=later)  # 3 of 3: one wake, and the delivery is let go
    assert len(world.wakes) == 1
    text = _wake_text(world)
    assert f'{WAKES} tooling errors' in text and 'not a CI failure' in text
    assert text.count('timed out after 120s') == 2 and 'unexpected end of JSON input' in text
    assert 'ci on #736 failed' not in text
    assert replayq.entries() == [] and not W._seen().get('tooling')


def test_a_success_between_errors_starts_the_count_again(world):
    world.fail = TIMEOUT
    deliver(world, 'd1')
    world.fail = None
    W.replay_pending(world.Ex, now=later)
    world.fail = TIMEOUT
    deliver(world, 'd2')
    W.replay_pending(world.Ex, now=later)
    assert world.wakes == []  # 1 + 1 after a success, never 3 in a row


def test_a_real_error_still_wakes_at_once(world):
    world.fail = KeyError('headRefOid')
    deliver(world, 'd1')
    assert len(world.wakes) == 1 and 'ci on #736 failed' in _wake_text(world)
    assert replayq.entries() == []


def test_the_same_pr_number_in_two_repos_counts_apart(world):
    """Class 4: the count is keyed by repo, action kind and PR."""
    ex = world.Ex()
    plat = W.Action('ci', 736, 'x', {'d': 'd1', 'repo': 'tangentcode/platform'})
    swarm = W.Action('ci', 736, 'x', {'d': 'd1', 'repo': 'tangentcode/tangentswarm'})
    for a in (plat, swarm, plat):
        ex.tooling(a, TIMEOUT)
        ex.limited = None
    assert world.wakes == []
    led = W._seen()['tooling']
    assert len(led[ex._tool_key(plat)]) == 2 and len(led[ex._tool_key(swarm)]) == 1
    assert ex._tool_key(plat) != ex._tool_key(swarm)


def test_a_card_action_is_keyed_by_its_card_not_by_the_repo_a_handler_sets(world):
    """Codex on PR #346: a Project 6 'ready' action has pr 0, and do_ready sets self.repo to the
    card's repo while it runs. The count must stay on that card: the replay that works clears
    it, and another card's errors never add to it."""
    calls = []

    class Ex(world.Ex):
        def do_ready(self, a):
            calls.append(a.args['node'])
            if world.fail is not None:  # the node read times out before the repo is known
                raise world.fail
            self.repo = 'tangentcode/tangentswarm'  # what the real do_ready does after the read
            self.note('ready done')
    world.Ex = Ex

    def card(d, node):
        W.enqueue('projects_v2_item', d, {'d': d, 'acts': ['ready'], 'n': 0, 'node': node, 'board': 6})
        W.drain(world.Ex)
    world.fail = TIMEOUT
    card('d1', 'PVTI_a')
    card('d2', 'PVTI_b')  # waits behind d1 in the queue: not run yet
    led = W._seen()['tooling']
    assert list(led) == [Ex._tool_key(W.Action('ready', 0, '', {'node': 'PVTI_a', 'board': 6}))]
    world.fail = None
    W.replay_pending(world.Ex, now=later)  # both run now
    assert calls == ['PVTI_a', 'PVTI_a', 'PVTI_b'] and replayq.entries() == []
    assert not W._seen().get('tooling')  # the success cleared the very key the failure wrote
    ex = world.Ex()
    for i in range(WAKES):  # one error on each of WAKES other cards: no card reaches the threshold
        ex.tooling(W.Action('ready', 0, '', {'node': f'PVTI_other{i}', 'board': 6}), TIMEOUT)
        ex.repo, ex.limited = 'tangentcode/tangentswarm', None  # as a handler left it
    assert world.wakes == [] and len(W._seen()['tooling']) == WAKES


def test_two_writers_at_once_lose_no_count(world, monkeypatch):
    """Class 2: the count is a read-modify-write of the SEEN file under its lock."""
    monkeypatch.setattr(W, 'TOOL_WAKE_AFTER', 1000)
    a = W.Action('ci', 736, 'x', {'d': 'd1'})
    errs = []

    def worker():
        try:
            for _ in range(10):
                world.Ex().tooling(a, TIMEOUT)
        except Exception as e:  # pragma: no cover
            errs.append(e)
    ts = [threading.Thread(target=worker) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs and len(W._seen()['tooling'][W.Executor._tool_key(a)]) == 40


def test_a_duplicate_delivery_is_held_once(world):
    """Class 5: a redelivery of a held delivery keeps the one queue file."""
    world.fail = TIMEOUT
    deliver(world, 'd1')
    deliver(world, 'd1')
    assert len(replayq.entries()) == 1 and world.wakes == []


def test_old_errors_drop_out_of_the_window(world, monkeypatch):
    ex = world.Ex()
    a = W.Action('ci', 736, 'x', {'d': 'd1'})
    t0 = 1_800_000_000.0
    ex.tooling(a, TIMEOUT, now=lambda: t0)
    ex.tooling(a, TIMEOUT, now=lambda: t0 + 1)
    ex.tooling(a, TIMEOUT, now=lambda: t0 + W.TOOL_WINDOW + 2)  # the first two are too old
    assert world.wakes == []
    assert len(W._seen()['tooling'][ex._tool_key(a)]) == 1


# -- tangentswarm #751: a GitHub 5xx on the webhook's PR read is held, not a CI failure -------

FIVE = RuntimeError('gh api repos/tangentcode/platform/pulls/1188 --jq ...: gh: HTTP 503')


def test_a_503_on_the_pr_read_is_held_for_replay_and_wakes_no_one(world):
    world.fail = FIVE
    deliver(world, 'd1', n=1188)
    assert world.wakes == []
    [p] = replayq.entries()
    assert replayq.read(p)['delivery'] == 'd1'
    rows = W.eventdb.store().rows("delivery='d1' AND stage='handled'")
    assert f'tooling error 1 of {WAKES}, not a CI failure' in rows[0]['notes']
    assert not rows[0]['error'] and 'failed' not in rows[0]['notes']


def test_the_503_is_replayed_and_runs_once_github_answers(world):
    world.fail = FIVE
    deliver(world, 'd1', n=1188)
    world.fail = None
    W.replay_pending(world.Ex, now=later)
    assert world.ran == [('d1', 'ci')] and replayq.entries() == [] and world.wakes == []


def test_later_ci_events_after_a_503_run_and_are_not_deduped(world):
    """The 503 sends no exception, so a later CI event for the PR is not dropped as
    'exception already sent': it runs (or is held behind the first, in order)."""
    world.fail = FIVE
    deliver(world, 'd1', n=1188)
    deliver(world, 'd2', n=1188)
    assert world.wakes == []
    assert not any('already sent' in (r['notes'] or '') for r in W.eventdb.store().rows("stage='handled'"))
    world.fail = None
    W.replay_pending(world.Ex, now=later)
    assert sorted(world.ran) == [('d1', 'ci'), ('d2', 'ci')] and replayq.entries() == []


def test_a_duplicate_503_delivery_is_held_once(world):
    world.fail = FIVE
    deliver(world, 'd1', n=1188)
    deliver(world, 'd1', n=1188)
    assert len(replayq.entries()) == 1 and world.wakes == []
