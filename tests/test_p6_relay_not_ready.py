"""tangentswarm #335: a Codex relay to a Project 6 worker whose prompt is not empty is kept,
sent by a later pass, and told to the coordinator (MethBot) once when that lasts. A park whose
/exit fails because the prompt is not empty says so."""
import json

import pytest

import cloudfake
from tangentswarm import alerts, cloudworkers, tslaunch, parking, slots, stuck
from tangentswarm import webhook as W

TS = 'tangentcode/tangentswarm'
METH = 'tangentcode/methodology'
HEAD = 'a' * 40
WORKER = [dict(cwd='/v/tangentswarm.fix-x', branch='fix-x', pane='%7')]


@pytest.fixture(autouse=True)
def no_swarmbot(monkeypatch):
    """slots.clear_and_retry reports a stuck pane to swarmbot: kept here, never posted."""
    said = []
    monkeypatch.setattr(alerts, 'alert', lambda text, key, pr=None: said.append(key) or True)
    return said


class AgentNotReady(RuntimeError):  # as Host.tell raises it from the deployed tmux modules
    pass


class AgentBlocked(AgentNotReady):
    pass


def refuse(pane, text):
    raise AgentNotReady(f"{pane}: never reached an empty prompt (the user may be typing); nothing sent")


def keep_relay(text, n=73, repo=TS, tell=refuse, claudes=WORKER):
    return slots.tell_p6(repo, n, 'fix-x', text, claudes=claudes, tell=tell, keep=True)


def texts(repo=TS, n=73):
    return [t['text'] for t in (parking.pending().get(f'{repo}#{n}') or {}).get('texts') or []]


def retry(tell_fn, now, coord=None, out=None):
    return parking.retry_held(wake_fn=lambda p: 1 / 0, tell_fn=tell_fn, now=now,
                              coord=coord or (lambda *a: 1 / 0), out=(out or (lambda s: None)))


def not_ready_tell(repo, n, branch, text):
    return False, '%7: not sent: AgentNotReady: %7: never reached an empty prompt'


# -- a relay that gets AgentNotReady is kept, and a later pass sends it ----------------------------

def test_a_relay_that_is_not_ready_is_kept_and_a_later_pass_sends_it():
    ok, note = keep_relay('Codex: fix the lock')
    assert ok and 'kept' in note and texts() == ['Codex: fix the lock']
    rec = parking.pending()[f'{TS}#73']
    assert rec['branch'] == 'fix-x' and rec['not_ready_since']

    # still not ready: kept, nothing sent
    done, left = retry(lambda r, n, b, t: slots.tell_p6(r, n, b, t, claudes=WORKER, tell=refuse), now=1)
    assert done == [] and left == 1 and texts() == ['Codex: fix the lock']

    # the prompt is empty now: the pass sends it and the record is gone
    told = []
    done, left = retry(lambda r, n, b, t: slots.tell_p6(r, n, b, t, claudes=WORKER,
                                                         tell=lambda p, x: told.append((p, x))), now=2)
    assert told == [('%7', 'Codex: fix the lock')] and done == [f'{TS}#73'] and left == 0


def test_without_keep_a_not_ready_relay_still_fails_and_is_not_kept():
    ok, note = slots.tell_p6(TS, 73, 'fix-x', 'x', claudes=WORKER, tell=refuse)
    assert not ok and 'never reached an empty prompt' in note and parking.pending() == {}


def test_a_failure_that_is_not_a_full_prompt_is_not_kept():
    def boom(pane, text):
        raise RuntimeError('tmux: no server')
    ok, note = keep_relay('x', tell=boom)
    assert not ok and 'RuntimeError' in note and parking.pending() == {}


def test_a_blocking_screen_is_kept_too():
    def blocked(pane, text):
        raise AgentBlocked(f"{pane}: agent is on the trust screen; nothing sent (press 1)")
    ok, note = keep_relay('x', tell=blocked)
    assert ok and texts() == ['x']


# -- a duplicate Codex event is kept once -------------------------------------------------------

def test_the_same_relay_twice_is_kept_once_and_not_sent_again():
    assert keep_relay('Codex: fix the lock')[0]
    tried = []
    ok, note = keep_relay('Codex: fix the lock', tell=lambda p, t: tried.append(t))
    assert ok and 'kept already' in note and tried == []     # never sent ahead of the kept copy
    assert texts() == ['Codex: fix the lock']


def test_hold_wake_keeps_a_text_once_under_its_lock():
    assert parking.hold_wake(TS, 73, 'fix-x', text='a') is True
    assert parking.hold_wake(TS, 73, 'fix-x', text='a') is False
    assert parking.hold_wake(TS, 73, 'fix-x', text='b') is True
    assert texts() == ['a', 'b']


def test_the_same_pr_number_in_two_repos_is_kept_apart():
    assert keep_relay('for ts')[0]
    assert keep_relay('for ts', repo=METH)[0]            # the same text: another repo, kept again
    assert texts() == ['for ts'] and texts(METH) == ['for ts']


# -- a not-ready spell past the limit tells the coordinator once -------------------------------

def test_a_not_ready_spell_past_the_limit_tells_the_coordinator_once():
    told = []

    def coord(repo, n, key, reason):
        told.append((repo, n, key, reason))
        return True, 'MethBot was told'
    parking.hold_wake(TS, 73, 'fix-x', text='x', not_ready=True, now=1000)
    retry(not_ready_tell, now=1000 + stuck.STUCK_AFTER - 1, coord=coord)
    assert told == []                                     # not yet: the user may be typing
    retry(not_ready_tell, now=1000 + stuck.STUCK_AFTER, coord=coord)
    retry(not_ready_tell, now=1000 + 3 * stuck.STUCK_AFTER, coord=coord)
    assert len(told) == 1
    repo, n, key, reason = told[0]
    assert (repo, n, key) == (TS, 73, 'relay-not-ready@1000') and 'fix-x' in reason
    assert texts() == ['x']                               # the relay is still kept


def test_a_blocking_screen_tells_the_coordinator_at_once():
    told = []
    parking.hold_wake(TS, 73, 'fix-x', text='x', not_ready=True, now=1000)
    retry(lambda *a: (False, '%7: not sent: AgentBlocked: %7: agent is on the trust screen'), now=1001,
          coord=lambda *a: told.append(a) or (True, 'told'))
    assert len(told) == 1 and 'blocking screen' in told[0][3]


def test_a_failed_coordinator_tell_is_tried_again_on_the_next_pass():
    calls = []

    def coord(repo, n, key, reason):
        calls.append(key)
        return len(calls) > 1, 'no head sha' if len(calls) == 1 else 'told'
    parking.hold_wake(TS, 73, 'fix-x', text='x', not_ready=True, now=0)
    retry(not_ready_tell, now=stuck.STUCK_AFTER, coord=coord)
    assert 'not_ready_told' not in parking.pending()[f'{TS}#73']   # no success recorded
    retry(not_ready_tell, now=stuck.STUCK_AFTER + 1, coord=coord)
    retry(not_ready_tell, now=stuck.STUCK_AFTER + 2, coord=coord)
    assert calls == ['relay-not-ready@0', 'relay-not-ready@0']


def test_another_failure_or_a_sent_relay_ends_the_spell():
    told = []
    coord = lambda *a: told.append(a) or (True, 'told')  # noqa: E731
    parking.hold_wake(TS, 73, 'fix-x', text='x', not_ready=True, now=0)
    retry(lambda *a: (False, 'no live Claude on branch fix-x'), now=stuck.STUCK_AFTER, coord=coord)
    assert told == [] and 'not_ready_since' not in parking.pending()[f'{TS}#73']
    retry(not_ready_tell, now=stuck.STUCK_AFTER + 5, coord=coord)          # a new spell starts here
    retry(not_ready_tell, now=2 * stuck.STUCK_AFTER, coord=coord)
    assert told == []
    retry(not_ready_tell, now=2 * stuck.STUCK_AFTER + 5, coord=coord)
    assert [a[2] for a in told] == [f'relay-not-ready@{stuck.STUCK_AFTER + 5}']


def test_two_repos_with_the_same_pr_number_have_their_own_spells():
    told = []
    coord = lambda repo, n, key, reason: told.append(repo) or (True, 'told')  # noqa: E731
    parking.hold_wake(TS, 73, 'fix-x', text='x', not_ready=True, now=0)
    parking.hold_wake(METH, 73, 'fix-x', text='x', not_ready=True, now=stuck.STUCK_AFTER)
    retry(not_ready_tell, now=stuck.STUCK_AFTER, coord=coord)
    assert told == [TS]


def test_tell_coordinator_sends_one_methbot_exception_with_the_head():
    sent = []
    ok, note = parking.tell_coordinator(TS, 73, 'relay-not-ready@5', 'why', head_fn=lambda r, n: HEAD,
                                        tell=lambda *a, **k: sent.append((a, k)) or True)
    assert ok and note == 'MethBot was told'
    (kind, repo, pr), kw = sent[0]
    assert (kind, repo, pr, kw['head'], kw['key']) == ('exception', TS, 73, HEAD, 'relay-not-ready@5')
    assert not list(tslaunch.pending_dir().glob('*.json'))


def test_tell_coordinator_keeps_a_failed_post():
    ok, note = parking.tell_coordinator(TS, 73, 'k', 'why', head_fn=lambda r, n: HEAD,
                                        tell=lambda *a, **k: 'the POST failed')
    assert ok and 'kept' in note
    kept = [json.loads(p.read_text()) for p in tslaunch.pending_dir().glob('*.json')]
    assert [(x['repo'], x['pr'], x['key']) for x in kept] == [(TS, 73, 'k')]


def test_a_tell_whose_head_cannot_be_read_is_kept_and_sent_later():
    """Codex on PR #392 (P2): a failed head read lost the park alert. Now it is kept on disk,
    and tslaunch.retry_pending reads the head again and sends it."""
    sent = []
    tell = lambda *a, **k: sent.append((a, k)) or True  # noqa: E731
    ok, note = parking.tell_coordinator(TS, 73, 'park-not-ready', 'why', head_fn=lambda r, n: None, tell=tell)
    assert ok and 'could not be read' in note and sent == []
    assert len(list(tslaunch.pending_dir().glob('*.json'))) == 1
    assert tslaunch.retry_pending(tell=tell, head_fn=lambda r, n: None) == (0, 1)    # still no head: kept
    assert tslaunch.retry_pending(tell=tell, head_fn=lambda r, n: HEAD) == (1, 0)
    (kind, repo, pr), kw = sent[0]
    assert (kind, repo, pr, kw['head'], kw['key']) == ('exception', TS, 73, HEAD, 'park-not-ready')
    assert not list(tslaunch.pending_dir().glob('*.json'))


def test_a_park_alert_with_no_head_yet_is_kept_by_execute(monkeypatch):
    monkeypatch.setattr(parking, 'pr_head', lambda repo, n: None)
    req = dict(op='park', mode='park', repo=TS, pr=73, branch='fix-x')
    out = parking.execute(req, find_worker=lambda r, b: ({'pane': '%55'}, None),
                          park_fn=lambda pane, **kw: (False, '%55: not parked: the input box is not empty'))
    assert out['parked'] is False and out['told'] is True
    kept = [json.loads(p.read_text()) for p in tslaunch.pending_dir().glob('*.json')]
    assert [(x['repo'], x['pr'], x['key'], x['resolve_head']) for x in kept] == [(TS, 73, 'park-not-ready', True)]


# -- Codex on PR #392 (P1): the PR and its card are read again before a kept relay goes in ------

def test_a_kept_relay_of_a_parked_card_or_closed_pr_is_dropped_not_sent(tmp_path):
    from test_parking import park_row, worktree
    park_row(worktree(tmp_path))
    for n in (73, 74):
        keep_relay('Codex: x', n=n)
    gate = lambda repo, n: 'drop: the PR is open and its card is in Blocked' if n == 73 else None  # noqa: E731
    woke, sent = [], []
    done, left = parking.retry_held(wake_fn=lambda p: woke.append(p) or (True, 'resumed'),
                                    tell_fn=lambda r, n, b, t: sent.append(n) or (True, 'sent'),
                                    gate=gate, out=lambda s: None)
    assert woke == ['%55'] and sent == [74] and done == [f'{TS}#74'] and left == 0   # one wake: #74's; #73 none


def test_a_kept_relay_waits_when_the_pr_cannot_be_read():
    keep_relay('Codex: x')
    done, left = parking.retry_held(wake_fn=lambda p: 1 / 0, tell_fn=lambda *a: 1 / 0,
                                    gate=lambda repo, n: 'wait: the PR state could not be read', out=lambda s: None)
    assert done == [] and left == 1 and texts() == ['Codex: x']


def test_a_card_moved_to_blocked_between_two_passes_stops_the_relay():
    """Interleaving: the card moves after the relay was kept; the next pass reads it again."""
    keep_relay('Codex: x')
    cols = {'col': 'In Progress'}
    gate = lambda repo, n: parking.pr_gate(repo, n, state_fn=lambda r, k: 'OPEN',  # noqa: E731
                                           col_fn=lambda r, k: cols['col'])
    retry(not_ready_tell, now=1, coord=lambda *a: (True, 'told'))
    assert texts() == ['Codex: x']
    cols['col'] = 'Blocked'
    done, left = parking.retry_held(wake_fn=lambda p: 1 / 0, tell_fn=lambda *a: 1 / 0, gate=gate, out=lambda s: None)
    assert done == [] and left == 0 and parking.pending() == {}


def test_pr_gate_reads_the_pr_state_and_the_card():
    from tangentswarm import board
    g = lambda state, col, **k: parking.pr_gate(TS, 73, state_fn=lambda r, n: state, col_fn=lambda r, n: col)  # noqa: E731
    assert g('OPEN', board.IN_PROGRESS) is None and g('OPEN', None) is None
    for col in (board.DONE, board.CANCELED, board.BLOCKED):
        assert g('OPEN', col).startswith('drop:')
    assert g('MERGED', board.IN_PROGRESS).startswith('drop:') and g('CLOSED', None).startswith('drop:')
    assert g(None, None).startswith('wait:')
    assert parking.pr_gate(TS, 73, state_fn=lambda r, n: 1 / 0, col_fn=lambda r, n: None).startswith('wait:')


# -- the webhook relay keeps; the park says so --------------------------------------------------

def test_the_project_6_codex_relay_asks_tell_p6_to_keep(monkeypatch):
    seen = []
    monkeypatch.setattr(slots, 'tell_p6', lambda *a, **k: seen.append(k) or (True, 'kept'))
    gh = cloudfake.GitHub().item(TS, 73)  # the relay asks first if a cloud worker has the PR (#1054)
    ex = W.Executor(g={'gql': gh.gql}, dry=False)
    ex.repo = TS
    monkeypatch.setattr(ex, 'head_branch', lambda n: 'fix-x', raising=False)
    assert ex._to_worker(73, 'Codex: x') == (True, 'kept')
    assert seen == [{'keep': True}] and gh.asked == [cloudworkers.MARK_Q]


@pytest.mark.parametrize('fail, local', [
    (None, False),                 # a cloud thread has the PR: the relay goes there
    ('comments(last', False),      # it has the cloud mark, but its thread is not read: never a local worker
    (cloudworkers.MARK_Q, True),   # nothing is known: the local way, as before
])
def test_the_relay_of_a_cloud_pr_never_asks_a_local_worker(monkeypatch, fail, local):
    """tangentswarm #1054: the neighbors of the relay above."""
    seen, sent = [], []
    monkeypatch.setattr(slots, 'tell_p6', lambda *a, **k: seen.append(k) or (True, 'kept'))
    monkeypatch.setattr(cloudworkers, 'tell', lambda repo, n, text, **k: sent.append((repo, n, text)) or (True, 'sent'))
    gh = cloudfake.by_hand(TS, 73)
    gh.fail = fail
    ex = W.Executor(g={'gql': gh.gql}, dry=False)
    ex.repo = TS
    monkeypatch.setattr(ex, 'head_branch', lambda n: 'fix-x', raising=False)
    ok, _ = ex._to_worker(73, 'Codex: x')
    assert bool(seen) == local and sent == ([(TS, 73, 'Codex: x')] if fail is None else [])
    assert ok == (fail != 'comments(last')


def test_a_park_whose_exit_is_refused_says_the_prompt_is_not_empty(tmp_path):
    from test_parking import FakeOps, open_lock, worktree
    ops = FakeOps(cwd=worktree(tmp_path))
    ops.tell = refuse
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and '/exit was not sent: its prompt is not empty' in note
    assert [r['event'] for r in parking.read_rows()] == ['park', 'live'] and parking.active() == {}
    assert parking.not_ready(note)


def test_execute_tells_the_coordinator_when_a_park_fails_on_a_full_prompt():
    told = []
    req = dict(op='park', mode='park', repo=TS, pr=73, branch='fix-x')
    worker = lambda repo, branch: ({'pane': '%55'}, None)  # noqa: E731
    tell = lambda repo, n, key, reason: told.append((repo, n, key)) or (True, 'MethBot was told')  # noqa: E731
    out = parking.execute(req, find_worker=worker, tell=tell,
                          park_fn=lambda pane, **kw: (False, '%55: not parked: the input box is not empty (typed)'))
    assert out['ok'] and out['parked'] is False and out['told'] is True and 'MethBot was told' in out['note']
    assert told == [(TS, 73, 'park-not-ready')]
    out = parking.execute(req, find_worker=worker, tell=tell,
                          park_fn=lambda pane, **kw: (False, '%55: not parked: the screen changed while it settled'))
    assert out['parked'] is False and len(told) == 1                       # another reason: no tell


def test_only_a_refused_exit_counts_as_not_sent():
    """After the rebase on #366: a /exit that was never typed (prompt not empty, a blocking
    screen) is a refusal. A submit error after /exit was typed, or a menu note, is not."""
    assert parking.exit_refused('%55: never reached an empty prompt (the user may be typing); nothing sent')
    assert parking.exit_refused('%55: agent is on the trust screen; nothing sent (press 1)')
    assert not parking.exit_refused('could not confirm the submit: unconfirmed. Last lines on screen:')
    assert not parking.exit_refused('(no confirming Enter: the menu is gone)')
    assert not parking.exit_refused('')
