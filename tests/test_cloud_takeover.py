"""tangentswarm #1062: a cloud run that was started by hand. The `cloud` label of the PR, or of an issue
it closes, stops each resume of its local session, and `swarm-cloud-workers adopt` registers the run.
Every process, GitHub call and vendor CLI is a fake: no network."""
import json
import threading

import pytest

import cloudfake as G
from tangentswarm import board, cloudworkers as C, parking, slots, swarm_parking
from test_cloudworkers import DONE, H1, KEY, METH, PR, S1, STARTED, T1, TS, Host, claude, codex, say
from test_parking import FakeHost, FakeOps, FakeSP, park_row, worktree

pytestmark = pytest.mark.usefixtures('cloud_bins')
CLOUD, NONE = {'nodes': [{'name': 'cloud'}]}, {'nodes': [{'name': 'bug'}]}


def node(labels=NONE, closes=(), n=73, state='OPEN'):
    return {'number': n, 'state': state, 'labels': labels, 'closingIssuesReferences': {'nodes': [
        {'number': i, 'repository': {'nameWithOwner': r}, 'labels': x} for r, i, x in closes]}}


class GitHub:
    """The label read. prs: {branch: [PR node]}; by_n: {number: PR node}; fail: what the read raises."""

    def __init__(self, prs=None, by_n=None):
        self.prs, self.by_n, self.reads, self.fail = prs or {}, by_n or {}, [], None

    def __call__(self, argv):
        v = dict(x.split('=', 1) for x in argv if '=' in x)
        self.reads.append((f"{v['owner']}/{v['name']}", v['b'], v.get('n')))
        if self.fail:
            raise self.fail
        mine = f"{v['owner']}/{v['name']}" == TS
        r = {'pullRequests': {'nodes': self.prs.get(v['b'], []) if mine else []}}
        if 'n' in v:
            r['issueOrPullRequest'] = self.by_n.get(int(v['n'])) if mine else None
        return json.dumps({'data': {'repository': r}})


@pytest.fixture
def gh(monkeypatch):
    g = GitHub()
    monkeypatch.setattr(C, '_gh', g)
    return g


@pytest.fixture
def parked(tmp_path):
    """The parked session of TS#73 on fix-x, in pane %55: (ops, host)."""
    wt = worktree(tmp_path)
    park_row(wt)
    ops = FakeOps(cwd=wt)
    ops.gone = True
    return ops, FakeHost(ops)


def wake(parked, **kw):
    ops, host = parked
    return parking.wake('%55', ops=ops, sp=FakeSP(), host=host, **{'admit_fn': lambda sp, h: None, **kw})


@pytest.fixture
def h(monkeypatch):
    host = Host()
    host.pr['branch'] = 'b1'
    monkeypatch.setattr(C, 'Host', lambda: host)
    return host


# -- the label -----------------------------------------------------------------------------------

@pytest.mark.parametrize('pr, where', [
    (node(CLOUD), f'{TS}#73'),
    (node({'nodes': [{'name': ' Cloud '}]}), f'{TS}#73'),
    (node(closes=[(TS, 9, NONE), (METH, 12, CLOUD)]), f'{METH}#12'),  # the issue can live in another repo
    (node(closes=[(TS, 9, NONE)]), None),
    (node(CLOUD, state='MERGED'), None)])
def test_the_label_of_the_pr_or_of_an_issue_it_closes_blocks_the_wake(gh, pr, where):
    gh.prs['b1'] = [pr]
    why = C.blocks_wake(TS, 'b1')
    assert (where in why and '`cloud` label' in why) if where else why is None
    assert C.blocks_wake(METH, 'b1') is None  # class 4: the same branch name in another repo


def test_a_parked_copy_on_another_branch_is_found_by_its_pr_number(gh):
    gh.by_n[73] = node(CLOUD)
    assert C.blocks_wake(TS, 'fix-x-v2') is None and C.blocks_wake(TS, 'fix-x-v2', '73')


def test_a_seen_label_is_not_read_again_for_a_while_and_no_label_is_always_read(gh, monkeypatch):
    monkeypatch.setattr(C, 'LABEL_TTL', 50)
    now = [1000.0]
    monkeypatch.setattr(C.time, 'time', lambda: now[0])
    for _ in range(2):
        assert C.blocks_wake(TS, 'b1') is None
    gh.prs['b1'] = [node(CLOUD)]
    for _ in range(3):
        assert C.blocks_wake(TS, 'b1')
    assert len(gh.reads) == 3
    gh.prs['b1'] = [node()]  # the label was taken off
    now[0] += C.LABEL_TTL
    assert C.blocks_wake(TS, 'b1') is None and C.label_seen(TS, 'b1') is None


@pytest.mark.parametrize('answer', ['{"errors": [{"message": "x"}], "data": {"repository": null}}', '{}', 'no json'])
def test_labels_that_cannot_be_read_block_and_are_not_kept(monkeypatch, answer):
    monkeypatch.setattr(C, '_gh', lambda argv: answer)
    assert C.UNREAD in C.blocks_wake(TS, 'b1') and C._SEEN == {}


# -- every path that resumes ----------------------------------------------------------------------

def test_a_wake_types_nothing_for_a_labeled_pr_and_resumes_one_with_no_label(gh, parked):
    gh.prs['fix-x'] = [node(CLOUD)]
    ok, note = wake(parked)
    assert not ok and '`cloud` label' in note and parked[1].typed == [] and parking.find(pane='%55')
    gh.prs['fix-x'] = [node()]
    C._SEEN.clear()
    assert wake(parked)[0] and len(parked[1].typed) == 1


def test_a_label_that_comes_while_the_wake_waits_still_stops_it(gh, parked):  # class 1
    ok, note = wake(parked, admit_fn=lambda sp, host: gh.prs.update({'fix-x': [node(CLOUD)]}))
    assert not ok and '`cloud` label' in note and parked[1].typed == []


def test_the_wake_of_the_board_is_dropped_for_a_label_and_kept_when_the_read_fails(gh, parked):
    req = dict(op='park', mode='wake', repo=TS, pr=73, branch='fix-x')
    run = lambda: parking.execute(req, find_worker=lambda *a: (None, 'none'), wake_fn=lambda p: 1 / 0)  # noqa: E731
    gh.prs['fix-x'] = [node(CLOUD)]
    out = run()
    assert out['ok'] and 'nothing to wake' in out['note'] and parking.pending() == {}
    C._SEEN.clear()
    gh.fail = RuntimeError('HTTP 502')
    assert run()['ok'] and list(parking.pending()) == [f'{TS}#73']


@pytest.fixture
def relay(monkeypatch, parked):
    """The real wake on the fakes, for the relay paths; no live Claude on the branch."""
    real = parking.wake
    ops, host = parked
    monkeypatch.setattr(parking, 'wake', lambda pane, **kw: real(
        pane, ops=ops, sp=FakeSP(), host=host, admit_fn=lambda sp, h: None))
    monkeypatch.setattr(slots, 'p6_worker', lambda *a, **kw: (None, 'no live Claude'))
    return host


def test_a_relay_does_not_resume_a_labeled_pr_and_is_kept_when_the_read_fails(gh, relay):
    gh.prs['fix-x'] = [node(CLOUD)]
    ok, note = slots.tell_p6(TS, 73, 'fix-x', 'Fix P1')
    assert not ok and '`cloud` label' in note and relay.typed == [] and parking.pending() == {}
    C._SEEN.clear()
    gh.fail = RuntimeError('HTTP 502')
    ok, note = slots.tell_p6(TS, 73, 'fix-x', 'Fix P1')
    assert ok and 'kept' in note and relay.typed == [] and parking.is_kept(TS, 73, 'Fix P1')


def test_the_retries_read_a_labeled_pr_once_and_go_on_with_the_next(gh, relay):
    gh.prs['fix-x'] = [node(CLOUD)]
    parking.hold_wake(TS, 73, 'fix-x', text='Fix P1', now=1)
    parking.hold_wake(TS, 74, 'other', text='b', now=2)
    gates, sent = [], []
    for _ in range(3):
        parking.retry_held(tell_fn=lambda r, n, b, t: sent.append((n, t)) or (True, 'sent'), out=lambda s: None,
                           gate=lambda r, n: gates.append(n))
    assert sent == [(74, 'b')] and relay.typed == [] and parking.is_kept(TS, 73, 'Fix P1')
    assert gates.count(73) == 1 and len(gh.reads) == 1  # not once per card and minute


def test_a_failed_read_does_not_stop_the_retries_of_the_other_prs(gh, relay):
    gh.fail = RuntimeError('HTTP 404')
    parking.hold_wake(TS, 73, 'fix-x', text='a', now=1)
    parking.hold_wake(TS, 74, 'other', text='b', now=2)
    done, left = parking.retry_held(tell_fn=lambda *a: (True, 'sent'), out=lambda s: None)
    assert done == [f'{TS}#74'] and left == 1 and relay.typed == []


def test_a_relay_that_was_kept_before_the_adoption_goes_to_the_cloud_thread(gh, relay, monkeypatch):
    h = Host()
    h.pr['branch'] = 'fix-x'
    gh.prs['fix-x'] = [node(CLOUD)]
    parking.hold_wake(TS, 73, 'fix-x', text='Fix P1')
    parking.retry_held(out=lambda s: None)
    monkeypatch.setattr(C, 'Host', lambda: h)
    C.adopt(TS, 73, 'claude', S1)
    done, left = parking.retry_held(out=lambda s: None)
    assert done == [f'{TS}#73'] and left == 0 and [t for _, t in h.calls] == ['Fix P1'] and relay.typed == []


@pytest.fixture
def platform(monkeypatch, tmp_path):
    """A platform PR #7 whose Claude can be resumed: (run, host). run(**kw) revives it."""
    import subprocess
    import test_slots as S
    w = tmp_path / 'platform.b7'
    subprocess.run(['git', 'init', '-q', '-b', 'b7', str(w)], check=True)
    subprocess.run(['git', '-C', str(w), '-c', 'user.name=t', '-c', 'user.email=t@e', 'commit', '-q',
                    '--allow-empty', '-m', 'x'], check=True)
    slots.save({'parked': {'7': dict(session='sid-7', worktree=str(w))}, 'rework': {}})
    host = S.FakeHost()
    return (lambda out, **kw: slots.revive(7, 'go', out=out.append, sp=S.FakeSP(str(w)), host=host, claudes=[], **kw)), host


@pytest.mark.parametrize('dry', [False, True])
def test_a_platform_revive_is_refused_for_a_labeled_pr(monkeypatch, platform, dry):
    run, host = platform
    monkeypatch.setattr(C, '_gh', lambda argv: json.dumps({'data': {'repository': {
        'pullRequests': {'nodes': [node(CLOUD, n=7)]}}}}))
    out = []
    assert run(out, dry=dry) == 1 and '`cloud` label' in out[-1] and host.typed == []
    assert slots.load()['parked']['7']['session'] == 'sid-7'  # nothing is lost


def test_a_platform_revive_of_an_adopted_pr_goes_to_its_thread(monkeypatch, platform):
    run, host = platform
    h = Host()
    h.pr['branch'] = 'b7'
    monkeypatch.setattr(C, 'Host', lambda: h)
    C.adopt(slots.REPO, 7, 'claude', S1)
    assert run([]) == 0 and host.typed == [] and [t for _, t in h.calls] == ['go']


# -- a parked -vN copy is on another branch than its PR: every path passes the PR number ------------

COPY = 'fix-x-v2'


@pytest.fixture
def resume(monkeypatch, tmp_path):
    """resume(target, entry, window, branch): swarm-resume of a worktree of TS, with no Claude started."""
    import test_swarm_parking as P

    def run(target, entry=None, window='odd-name', branch=COPY, pr_list=''):
        monkeypatch.setattr(swarm_parking, 'LOCKS', tmp_path / 'locks')
        monkeypatch.setattr(swarm_parking, 'resolve', lambda host, key: (window, str(tmp_path), branch, entry))
        monkeypatch.setattr(swarm_parking, 'pr_of_worktree', lambda *a: pr_list)
        monkeypatch.setattr(parking, '_repo_of', lambda cwd: TS)
        host, log = P.FakeHost([]), []
        host.git = lambda wt, *a: type('R', (), {'stdout': branch + '\n', 'returncode': 0})()
        host.type_line = lambda *a: pytest.fail('a session was resumed')
        return swarm_parking.resume_main([target, '--force'], host=host, log=log.append), log[-1]
    return run


def test_swarm_resume_is_refused_for_a_labeled_pr(gh, resume):
    gh.prs['a'] = [node(CLOUD)]
    rc, said = resume('a', branch='a')
    assert rc == 1 and '`cloud` label' in said


@pytest.mark.parametrize('kw', [
    dict(target='odd-name', entry={'pr': '73'}),       # the parking registry
    dict(target='tangentswarm#73'), dict(target='#73'),  # the number that was typed
    dict(target='odd-name', pr_list='73')])            # the window name, or GitHub
@pytest.mark.parametrize('how', ['label', 'record'])
def test_swarm_resume_of_a_copy_checks_its_pr(gh, resume, h, kw, how):
    if how == 'label':
        gh.by_n[73] = node(CLOUD)
    else:
        h.pr['branch'] = 'fix-x'
        C.adopt(TS, 73, 'codex', T1)
    rc, said = resume(**kw)
    assert rc == 1 and ('`cloud` label' if how == 'label' else 'codex cloud worker') in said


@pytest.mark.parametrize('pr, window', [('73', 'odd-name'), ('', 'swarm-73-fix-x')])
def test_a_wake_of_a_copy_checks_its_pr_also_from_the_window_name(gh, tmp_path, monkeypatch, pr, window):
    monkeypatch.setattr(board, 'window_code', lambda repo: 'swarm')
    wt = worktree(tmp_path)
    park_row(wt, branch=COPY, pr=pr, window=window)
    ops = FakeOps(cwd=wt)
    ops.gone = True
    host = FakeHost(ops)
    gh.by_n[73] = node(CLOUD)
    ok, note = wake((ops, host))
    assert not ok and '`cloud` label' in note and host.typed == []


def test_a_copy_with_no_known_pr_is_judged_by_its_base_branch(gh):
    gh.prs['fix-x'] = [node(CLOUD)]
    assert C.blocks_wake(TS, COPY) and C.blocks_wake(METH, COPY) is None
    C._SEEN.clear()
    assert C.blocks_wake(TS, COPY, 80) is None  # its own PR is known: the base is another PR


def test_a_label_seen_for_a_copy_is_known_for_its_pr(gh):
    gh.by_n[73] = node(CLOUD)
    assert C.blocks_wake(TS, COPY, 73)
    assert C.label_seen(TS, 'fix-x', 73) and not C.label_seen(METH, 'fix-x', 73) and not C.label_seen(TS, 'fix-x', 74)


# -- with the lookup of #1054: a thread that a person named in a comment ------------------------------

def test_a_kept_relay_goes_to_a_thread_named_in_a_comment(gh, relay, h, monkeypatch):
    gh.prs['fix-x'] = [node(CLOUD)]
    parking.hold_wake(TS, 73, 'fix-x', text='Fix P1')
    monkeypatch.setattr(C, 'default_gql', lambda: G.by_hand(TS, 73, text=G.CLAUDE_BY_HAND).gql)
    done, left = parking.retry_held(out=lambda s: None)
    assert done == [f'{TS}#73'] and left == 0 and [t for _, t in h.calls] == ['Fix P1'] and relay.typed == []


def test_a_platform_revive_goes_to_a_thread_named_in_a_comment(platform, h, monkeypatch):
    run, host = platform
    monkeypatch.setattr(C, 'default_gql', lambda: G.by_hand(slots.REPO, 7, text=G.CLAUDE_BY_HAND).gql)
    out = []
    assert run(out, dry=True) == 0 and h.calls == [] and 'cloud worker' in out[-1]
    assert run(out) == 0 and [t for _, t in h.calls] == ['go'] and host.typed == []


@pytest.mark.parametrize('same', [True, False])
def test_adopt_keeps_the_worker_that_a_relay_recorded_for_one_text(h, same):
    h.fail['call'] = OSError('no route')
    w = C.cloud_worker(TS, PR, G.by_hand(TS, PR, text=G.CLAUDE_BY_HAND).gql)
    C.send(w, 'Fix CI', h)
    assert C.record(TS, PR)['hand'] and C.record(TS, PR)['pending'] == ['Fix CI']
    C.adopt(TS, PR, 'claude', G.CLAUDE if same else S1)
    r = C.record(TS, PR)
    assert r['status'] == C.RUNNING and not r.get('hand') and r['pending'] == ['Fix CI']
    h.fail.clear()
    C.poll(h)
    assert h.calls[-1][1] == 'Fix CI' and C.running(TS, n=PR)  # the record stays after the text


def test_adopt_keeps_the_codex_run_of_a_relay(h):
    C.send(C.cloud_worker(TS, PR, G.by_hand(TS, PR).gql), 'Fix CI', h)
    base = C.record(TS, PR)['base']
    C.adopt(TS, PR, 'codex', G.CODEX)
    assert C.record(TS, PR)['base'] == base
    h.pr['head'] = H1
    h.end(say('ok'), DONE)
    C.poll(h)
    assert h.dones == [(TS, PR, H1)] and C.record(TS, PR)['status'] == C.FINISHED


# -- adopt ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('agent, thread, want', [
    ('codex', T1, T1), ('claude', f'https://claude.ai/code/{S1}', S1), ('gemini', '1234567', '1234567')])
def test_adopt_registers_a_hand_takeover_as_a_live_worker(h, agent, thread, want):
    out = []
    assert C.main(['adopt', KEY, '--agent', agent, '--thread', thread], out=out.append) == 0
    r = C.record(TS, PR)
    assert r['status'] in C.LIVE and (r['agent'], r['thread'], r['branch']) == (agent, want, 'b1')
    assert C.blocks_wake(TS, 'b1') and C.owns(TS, PR) and C.running(TS, 'b1') and not C.can_take(METH, n=PR)
    assert (TS, 'b1') in C.live_branches()
    h.t += 5
    assert C.main(['adopt', KEY, '--agent', agent, '--thread', thread], out=out.append) == 0  # idempotent
    assert C.record(TS, PR) == r and 'registered already' in out[-1]
    C.poll(h)
    assert C.record(TS, PR)['status'] == C.RUNNING and h.spawns == h.calls == h.posts == h.told == []
    h.pr['state'] = 'closed'
    h.t += C.CLAUDE_EVERY
    C.poll(h)
    assert C.records() == {}


@pytest.mark.parametrize('argv', [['--agent', 'codex'], ['--thread', T1]])
def test_adopt_needs_the_agent_and_the_thread(h, argv, capsys):
    assert C.main(['adopt', KEY, *argv]) == 2 and C.records() == {}


@pytest.mark.parametrize('agent, thread, pr', [
    ('claude', T1, {}), ('codex', '--last', {}), ('codex', 'two words', {}), ('codex', T1, {'state': 'closed'}),
    ('codex', T1, {'repo': TS.upper()})])
def test_adopt_refuses_a_bad_id_a_closed_pr_and_another_spelling_of_the_repo(h, agent, thread, pr, capsys):
    h.pr.update(pr)
    assert C.main(['adopt', KEY, '--agent', agent, f'--thread={thread}']) == 1
    assert 'not adopted' in capsys.readouterr().err and C.records() == {}


def test_adopt_never_replaces_a_worker_that_takes_follow_ups(h):
    codex(h)
    before = C.record(TS, PR)
    with pytest.raises(RuntimeError, match='swarm-cloud-workers drop'):
        C.adopt(TS, PR, 'claude', S1)
    assert C.record(TS, PR) == before


@pytest.mark.parametrize('status', [C.UNSURE, C.FAILED])
def test_adopt_takes_the_place_of_a_dead_or_uncertain_record_and_keeps_its_texts(h, status):
    claude(h)
    C._update(KEY, status=status, pending=['Fix P1'])
    C.adopt(TS, PR, 'claude', 'session_02New')
    C.poll(h)
    assert h.calls[-1] == (['-p', '--cloud', 'session_02New', '--output-format', 'json'], 'Fix P1')


def test_two_adoptions_at_the_same_time_make_one_worker(h):  # class 2
    got = []

    def one(thread):
        try:
            got.append(C.adopt(TS, PR, 'codex', thread)['thread'])
        except RuntimeError:
            got.append(None)
    ts = [threading.Thread(target=one, args=(t,)) for t in (T1, 'other-thread')]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert got.count(None) == 1 and C.record(TS, PR)['thread'] in got


def test_a_start_after_the_adoption_makes_no_second_worker(h):
    C.adopt(TS, PR, 'codex', T1)
    assert codex(h)['already'] and h.spawns == []


def test_the_first_relay_to_an_adopted_codex_thread_gives_it_a_stream(h):
    C.adopt(TS, PR, 'codex', T1)
    h.log = STARTED
    ok, note = C.tell(TS, PR, 'Fix P1')
    assert ok and h.spawns == [(['exec', 'resume', '--cloud', '--json', T1, '-'], 'Fix P1')]
    h.pr.update(head=H1, draft=False)
    h.t += C.CLAUDE_EVERY
    C.poll(h)
    assert C.record(TS, PR)['status'] == C.RUNNING  # its log is the status now, not its PR
    h.end(say('ok'), DONE)
    C.poll(h)
    assert h.dones == [(TS, PR, H1)] and C.record(TS, PR)['status'] == C.FINISHED


def test_a_relay_to_an_adopted_codex_thread_that_works_is_sent_later(h):  # class 3
    C.adopt(TS, PR, 'codex', T1)
    h.log = ''
    C.tell(TS, PR, 'Fix P1')
    h.end(err=f'the thread {C.ACTIVE_TURN}')
    C.poll(h)
    r = C.record(TS, PR)
    assert r['status'] == C.LOST and r['pending'] == ['Fix P1'] and h.told == []
    h.t += C.RETRY + 1
    h.log, h.up = STARTED, True
    C.poll(h)
    assert len(h.spawns) == 2 and 'Fix P1' in h.spawns[-1][1]


def test_a_quiet_adopted_thread_is_told_to_the_owner_bot(h):
    C.adopt(TS, PR, 'codex', T1)
    C.poll(h)
    h.t += C.QUIET + 1
    C.poll(h)
    assert len(h.told) == 1 and 'codex cloud worker' in h.told[0][2] and C.can_take(TS, n=PR)


def test_a_relay_to_gemini_goes_to_the_owner_bot_and_waits_when_it_cannot_be_told(h):
    C.adopt(TS, PR, 'gemini', '123')
    h.fail['owner'] = RuntimeError('no bot')
    C.tell(TS, PR, 'Fix P1')
    assert C.record(TS, PR)['pending'] == ['Fix P1']
    h.fail.clear()
    C.poll(h)
    assert len(h.told) == 1 and 'Fix P1' in h.told[0][2] and h.calls == [] and C.record(TS, PR)['pending'] == []


# -- a change while the end of a turn is handed on, outside the lock (classes 1 and 2) -----------------

def relay_turn(h, *lines, head=H1):
    """A relay to a codex thread of a person, whose turn ended with lines."""
    C.send(C.cloud_worker(TS, PR, G.by_hand(TS, PR).gql), 'Fix CI', h)
    h.pr['head'] = head
    h.end(*lines, DONE)


def during_the_handoff(h, monkeypatch, act, fail=None):
    """Run act once inside _finish, where no lock is held; then _finish goes on, or raises fail."""
    real, todo = C._finish, [act]

    def finish(host, r, message):
        if todo:
            todo.pop()()
            if fail:
                raise fail
        return real(host, r, message)
    monkeypatch.setattr(C, '_finish', finish)


@pytest.mark.parametrize('fail', [None, RuntimeError('HTTP 502')])
def test_an_adoption_during_the_handoff_of_a_relay_turn_stays_and_its_pr_is_handed_on(h, monkeypatch, fail):
    relay_turn(h, say('Fixed.'))
    during_the_handoff(h, monkeypatch, lambda: C.adopt(TS, PR, 'codex', G.CODEX), fail)
    C.poll(h)
    r = C.record(TS, PR)
    assert r and r['adopted'] and not r.get('hand') and C.blocks_wake(TS, 'b1')
    h.t += C.RETRY
    C.poll(h)
    assert h.dones == [(TS, PR, H1)] and h.told == [] and C.record(TS, PR)['status'] == C.FINISHED


def test_an_adoption_during_the_handoff_of_a_question_asks_it_once(h, monkeypatch):
    relay_turn(h, say('NEEDS-INPUT\nWhich?'))
    during_the_handoff(h, monkeypatch, lambda: C.adopt(TS, PR, 'codex', G.CODEX))
    C.poll(h)
    C.poll(h)
    assert len(h.asked) == 1 and C.record(TS, PR)['status'] == C.FINISHED and h.dones == []


def test_an_adoption_and_a_relay_during_the_handoff_send_the_relay(h, monkeypatch):
    relay_turn(h, say('Fixed.'))

    def act():
        C.adopt(TS, PR, 'codex', G.CODEX)
        C.tell(TS, PR, 'Fix P1')
        h.up = True
    during_the_handoff(h, monkeypatch, act)
    C.poll(h)
    assert h.spawns[-1][1] == 'Fix P1' and len(h.spawns) == 2 and C.record(TS, PR)['status'] == C.RUNNING


@pytest.mark.parametrize('fail', [None, RuntimeError('HTTP 502')])
@pytest.mark.parametrize('hand', [True, False])
def test_a_worker_that_took_the_place_during_the_handoff_is_not_touched(h, monkeypatch, fail, hand):
    if hand:
        relay_turn(h, say('Fixed.'))
    else:
        codex(h)
        h.pr['head'] = H1
        h.end(say('ok'), DONE)
    new = []

    def act():
        C.drop(TS, PR)
        new.append(C.adopt(TS, PR, 'claude', S1))
    during_the_handoff(h, monkeypatch, act, fail)
    C.poll(h)
    assert C.record(TS, PR) == new[0]


def test_a_relay_turn_with_no_adoption_still_leaves_no_record(h, monkeypatch):
    relay_turn(h, say('Fixed.'))
    during_the_handoff(h, monkeypatch, lambda: None)
    C.poll(h)
    assert C.records() == {} and h.dones == []


def test_an_adoption_after_the_push_of_a_running_turn_reports_no_missing_commit(h):
    relay_turn(h, say('Fixed.'))  # it pushed H1 and ended, and no poll saw it yet
    C.adopt(TS, PR, 'codex', G.CODEX)
    C.poll(h)
    assert h.dones == [(TS, PR, H1)] and h.told == []
