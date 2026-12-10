"""tangentswarm #465: a lifted hold gives the PR its worker back at once, and a person who
removes the `blocked` label by hand lifts the hold too. No network: every read and write is a
fake (the Hub of test_blocked)."""
import pytest

from tangentswarm import blocked as B, board, webhook as W
from tests.test_blocked import Hub, held

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'


class Resumes:
    """Fakes of the two worker paths; fail: the number of calls that raise first."""

    def __init__(self, monkeypatch, fail=0):
        self.calls, self.fail = [], fail
        monkeypatch.setattr(B, '_resume_p4', lambda n, branch, text: self('p4', PTW, n, text))
        self.manual = []
        monkeypatch.setattr(B, '_resume_p6', lambda repo, n, item, text, manual=False:
                            self.manual.append(manual) or self('p6', repo, n, text))

    def __call__(self, path, repo, n, text):
        if self.fail:
            self.fail -= 1
            raise RuntimeError('start boom')
        self.calls.append((path, repo, n))
        assert 'hold is lifted' in text
        return 'worker resumed'


# -- the lift resumes or starts the worker ------------------------------------------------------

# platform #748: a draft PR in In Progress, blocked by an issue that a merged PR closed
@pytest.mark.parametrize('repo,path', [(PTW, 'p4'), (TS, 'p6')])
def test_a_blocker_closed_by_a_merged_pr_resumes_the_in_progress_draft_at_once(monkeypatch, repo, path):
    h = Hub().add(TS, 203, state='CLOSED', kind='Issue').add(TS, 375, state='MERGED', closes=[(TS, 203)])
    h.add(repo, 748, labels=['blocked'], col=board.IN_PROGRESS).block((repo, 748), (TS, 203))
    r = Resumes(monkeypatch)
    rs = B.recheck([f'{TS}#375'], gql=h.gql, sh=h.sh)  # the merge hook's poke, not the timed sweep
    assert [x['state'] for x in rs] == ['lifted'] and h.items[(repo, 748)]['labels'] == []
    assert r.calls == [(path, repo, 748)] and h.items[(repo, 748)]['col'] == board.IN_PROGRESS
    B.sweep(gql=h.gql, sh=h.sh, repos=[repo])  # the backstop sweep: no second start
    assert r.calls == [(path, repo, 748)] and not list(B.wake_dir().glob('*.json'))


# platform #705/#706: a PR in Blocked goes to In Progress and gets its worker
def test_a_pr_in_blocked_moves_to_in_progress_and_gets_its_worker(monkeypatch):
    h = Hub().add(TS, 702, state='MERGED').add(PTW, 705, labels=['blocked'], comments=[held(f'{TS}#702')],
                                               col=board.BLOCKED)
    monkeypatch.setattr(B, '_move', lambda repo, n, kind, card, to, frm: h.items[(repo, n)].update(col=to))
    r = Resumes(monkeypatch)
    assert B.check(PTW, 705, gql=h.gql, sh=h.sh)['state'] == 'lifted'
    assert h.items[(PTW, 705)]['col'] == board.IN_PROGRESS and r.calls == [('p4', PTW, 705)]


# class 3: a failed start records nothing; the kept wake is retried, and the worker starts once
def test_a_failed_worker_start_is_kept_and_the_next_sweep_starts_it_once(monkeypatch):
    h = Hub().add(TS, 203, state='CLOSED').add(PTW, 748, labels=['blocked'], comments=[held()],
                                                col=board.IN_PROGRESS)
    r = Resumes(monkeypatch, fail=1)
    with pytest.raises(RuntimeError):
        B.check(PTW, 748, gql=h.gql, sh=h.sh)
    assert r.calls == [] and list(B.wake_dir().glob('*.json'))
    B.sweep(gql=h.gql, sh=h.sh, repos=[PTW])
    B.sweep(gql=h.gql, sh=h.sh, repos=[PTW])
    assert r.calls == [('p4', PTW, 748)] and not list(B.wake_dir().glob('*.json'))


# class 5: the same lift step twice (a kept wake sent again) starts one worker
def test_resume_worker_runs_once_per_key_and_only_marks_after_success():
    calls = []

    def p4(n, branch, text):
        calls.append(n)
        if len(calls) == 1:
            raise RuntimeError('boom')
        return 'ok'
    item = {'headRefName': 'b'}
    with pytest.raises(RuntimeError):
        B.resume_worker(PTW, 748, item, 'x closed', 'k1', p4=p4)
    assert B.resume_worker(PTW, 748, item, 'x closed', 'k1', p4=p4) == 'ok'
    assert 'before' in B.resume_worker(PTW, 748, item, 'x closed', 'k1', p4=p4)
    assert calls == [748, 748]
    assert B.resume_worker(PTW, 748, item, 'y closed', 'k2', p4=p4) == 'ok'  # a new hold: its own key
    assert calls == [748, 748, 748]


def test_a_repo_with_no_swarm_worker_is_not_marked(monkeypatch):
    monkeypatch.setattr(board, 'for_repo', lambda repo: None)
    assert 'no worker' in B.resume_worker('someone/else', 1, {}, 'x', 'k', p4=pytest.fail, p6=pytest.fail)


# -- Project 6: resume a live or parked worker, else start one --------------------------------

ITEM = {'headRefName': 'blk', 'url': 'u',
        'closingIssuesReferences': {'nodes': [{'number': 9, 'title': 'Other repo', 'repository': {'nameWithOwner': PTW}},
                                              {'number': 465, 'title': 'Unblock', 'repository': {'nameWithOwner': TS}}]}}


def test_p6_with_a_worker_resumes_it_and_never_starts_a_second_one():
    sent = []

    def revive(repo, n, text, out, branch_of):
        sent.append((repo, n, branch_of(repo, n)))
        out('sent')
        return 0
    note = B._resume_p6(TS, 468, ITEM, 'T', has_worker=lambda *a: True, revive=revive, launch=pytest.fail)
    assert sent == [(TS, 468, 'blk')] and 'sent' in note


def test_p6_a_refused_resume_raises_so_the_wake_is_retried():
    def revive(repo, n, text, out, branch_of):
        out('a park held the pane')
        return 1
    with pytest.raises(RuntimeError, match='refused'):
        B._resume_p6(TS, 468, ITEM, 'T', has_worker=lambda *a: True, revive=revive, launch=pytest.fail)


def test_p6_with_no_worker_launches_its_issue_in_the_same_repo():
    launched = []
    B._resume_p6(TS, 468, ITEM, 'T', has_worker=lambda *a: False, revive=pytest.fail,
                 launch=lambda repo, i, title, allow: launched.append((repo, i, title)) or 'queued')
    assert launched == [(TS, 465, 'Unblock')]  # class 4: never the other repo's #9


def test_p6_with_no_worker_and_no_issue_starts_a_worker_on_the_pr():
    """tangentswarm #474: no closing issue is no reason to stop: the worker starts on the PR."""
    item = dict(ITEM, closingIssuesReferences={'nodes': []})
    got = []
    B._resume_p6(TS, 468, item, 'T', has_worker=lambda *a: False, revive=pytest.fail, launch=pytest.fail,
                 launch_pr=lambda repo, n: got.append((repo, n)) or 'queued')
    assert got == [(TS, 468)]


def test_p6_with_no_worker_and_no_issue_queues_a_pr_launch_once(tmp_path, monkeypatch):
    from tangentswarm import brief, p6launch
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path)
    item = dict(ITEM, closingIssuesReferences={'nodes': []})
    note = B._resume_p6(TS, 468, item, 'Coordinator: go on', has_worker=lambda *a: False, revive=pytest.fail)
    assert 'p6launch of PR' in note and p6launch.in_flight() == {(TS, 468)}
    text = (tmp_path / 'unblocked-tangentswarm-468.md').read_text()
    assert 'closes: none' in text and 'Closes OWNER/REPO#N' in text and 'Coordinator: go on' in text
    # class 5: the same wake again while the launch waits starts no second one
    assert 'on its way' in B._resume_p6(TS, 468, item, 'x', has_worker=lambda *a: False, revive=pytest.fail)
    assert len(p6launch.spooled()) == 1


def test_the_unblocked_brief_names_the_pr_and_the_issue(tmp_path, monkeypatch):
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path)
    p = B.write_brief(TS, 468, 'blk', 'u', [(465, 'Unblock')], 'Coordinator: go on')
    text = p.read_text()
    assert p.parent == tmp_path and 'PR #468' in text and '#465' in text and 'Coordinator: go on' in text


# -- a person removes the label by hand ---------------------------------------------------------

def test_a_label_removed_by_hand_resumes_the_worker_once(monkeypatch):
    h = Hub().add(TS, 804).add(PTW, 748, col=board.IN_PROGRESS)  # the label is off already
    h.block((PTW, 748), (TS, 804))  # an open blocker: his removal overrides it
    r = Resumes(monkeypatch)
    note = B.unlabeled(PTW, 748, '2026-12-08T20:55:00Z', gql=h.gql)
    assert 'by hand' in note and r.calls == [('p4', PTW, 748)]
    B.unlabeled(PTW, 748, '2026-12-08T20:55:00Z', gql=h.gql)  # class 5: a duplicate delivery
    assert r.calls == [('p4', PTW, 748)] and not list(B.wake_dir().glob('*.json'))


def test_an_issue_unlabeled_by_hand_goes_from_blocked_to_backlog(monkeypatch):
    h = Hub().add(TS, 819, kind='Issue', col=board.BLOCKED)
    moved = []
    monkeypatch.setattr(B, '_move', lambda *a: moved.append(a[4]))
    Resumes(monkeypatch)
    B.unlabeled(TS, 819, 's', gql=h.gql)
    assert moved == [board.BACKLOG]


# class 1/5: a late event after the label came back, or on a closed item, does nothing
@pytest.mark.parametrize('state,labels', [('OPEN', ['blocked']), ('CLOSED', [])])
def test_a_stale_unlabeled_event_does_nothing(monkeypatch, state, labels):
    h = Hub().add(PTW, 748, state=state, labels=labels, col=board.IN_PROGRESS)
    r = Resumes(monkeypatch)
    B.unlabeled(PTW, 748, 's', gql=h.gql)
    assert r.calls == [] and not list(B.wake_dir().glob('*.json'))


# the lift's own removal fires an unlabeled event: it is not a second lift
def test_the_lifts_own_removal_is_not_a_second_resume(monkeypatch):
    h = Hub().add(TS, 203, state='CLOSED').add(PTW, 748, labels=['blocked'], comments=[held()],
                                                col=board.IN_PROGRESS)
    r = Resumes(monkeypatch)
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh)['state'] == 'lifted'
    assert 'own lift' in B.unlabeled(PTW, 748, 's', gql=h.gql)
    assert r.calls == [('p4', PTW, 748)]
    B.unlabeled(PTW, 748, 's2', gql=h.gql)  # a later removal by hand is his again
    assert r.calls == [('p4', PTW, 748)] * 2


def test_an_old_own_removal_record_does_not_hide_his_removal(monkeypatch):
    h = Hub().add(PTW, 748, col=board.IN_PROGRESS)
    r = Resumes(monkeypatch)
    B.own_unlabel(PTW, 748, now=1000.0)
    B.unlabeled(PTW, 748, 's', gql=h.gql, now=1000.0 + B.OWN_TTL + 1)
    assert r.calls == [('p4', PTW, 748)]


# class 4: the own-removal record of one repo never hides the same number in another
def test_own_removal_records_are_keyed_by_repo(monkeypatch):
    h = Hub().add(TS, 748, col=board.IN_PROGRESS)
    r = Resumes(monkeypatch)
    B.own_unlabel(PTW, 748)
    B.unlabeled(TS, 748, 's', gql=h.gql)
    assert r.calls == [('p6', TS, 748)]
    assert B.take_own_unlabel(PTW, 748) is True


# class 3: a failed step after a manual removal is kept and the sweep sends it
def test_a_failed_step_after_a_manual_removal_is_retried_by_the_sweep(monkeypatch):
    h = Hub().add(PTW, 748, col=board.IN_PROGRESS)
    r = Resumes(monkeypatch, fail=1)
    with pytest.raises(RuntimeError):
        B.unlabeled(PTW, 748, 's', gql=h.gql)
    assert list(B.wake_dir().glob('*.json'))
    B.sweep(gql=h.gql, sh=h.sh, repos=[PTW])
    assert r.calls == [('p4', PTW, 748)] and not list(B.wake_dir().glob('*.json'))


# -- the webhook rule -----------------------------------------------------------------------------

def _payload(event, label, n=748, repo=PTW):
    item = {'number': n, 'updated_at': '2026-12-08T20:55:00Z', 'draft': True, 'base': {'ref': 'main'}}
    p = {'action': 'unlabeled', 'label': {'name': label}, 'repository': {'full_name': repo}, 'sender': {'login': 'minbot'}}
    p['pull_request' if event == 'pull_request' else 'issue'] = item
    return p


@pytest.mark.parametrize('event', ['pull_request', 'issues'])
def test_an_unlabeled_blocked_event_is_an_unblock_action(event):
    acts = W.classify(event, _payload(event, 'blocked'), poke=False)
    assert [(a.kind, a.pr, a.args['stamp'], a.args['repo']) for a in acts] == \
        [('unblocked', 748, '2026-12-08T20:55:00Z', PTW)]


@pytest.mark.parametrize('event', ['pull_request', 'issues'])
def test_another_label_removed_is_still_skipped(event):
    assert [a.kind for a in W.classify(event, _payload(event, 'parked'), poke=False)] == ['skip']


def test_the_executor_runs_the_unblock_step_for_the_events_repo():
    ex = W.Executor(g={'gql': lambda q, **v: {}}, sh=lambda argv: None)
    got = []
    ex.unlabeled = lambda repo, n, stamp: got.append((repo, n, stamp)) or 'done'
    ex.run(W.classify('pull_request', _payload('pull_request', 'blocked', repo=TS), poke=False)[0])
    assert got == [(TS, 748, '2026-12-08T20:55:00Z')]


# -- Codex on PR #468, finding 1: the own-removal record is for a removal that took ---------------

def _lift_then_his_removal(monkeypatch, sh_for):
    """Lift platform #748 with sh_for(h) as the gh runner; then a person removes the label."""
    h = Hub().add(TS, 203, state='CLOSED').add(PTW, 748, labels=['blocked'], comments=[held()],
                                                col=board.IN_PROGRESS)
    r = Resumes(monkeypatch)
    res = B.check(PTW, 748, gql=h.gql, sh=sh_for(h))
    assert res['state'] == 'error' and h.items[(PTW, 748)]['labels'] == ['blocked'] and r.calls == []
    h.items[(PTW, 748)]['labels'] = []  # his removal by hand
    note = B.unlabeled(PTW, 748, 'his', gql=h.gql)
    return note, r


def test_a_delete_that_raises_and_leaves_the_label_does_not_hide_his_removal(monkeypatch):
    def sh_for(h):
        h.fail.add(('gh', 'api', '-X', 'DELETE'))
        return h.sh
    note, r = _lift_then_his_removal(monkeypatch, sh_for)
    assert 'by hand' in note and r.calls == [('p4', PTW, 748)]


# neighbor: the DELETE returns, but the label is still on (it did not take)
def test_a_delete_that_does_not_take_does_not_hide_his_removal(monkeypatch):
    def sh_for(h):
        real = h.sh
        return lambda argv: '' if argv[3:4] == ['DELETE'] else real(argv)
    note, r = _lift_then_his_removal(monkeypatch, sh_for)
    assert 'by hand' in note and r.calls == [('p4', PTW, 748)]


# neighbor: a new hold right after the removal puts the label back; the late own event and a
# later removal by hand
def test_a_label_put_back_after_a_new_hold_drops_the_record(monkeypatch):
    h = Hub().add(TS, 203, state='CLOSED').add(TS, 9).add(PTW, 748, labels=['blocked'], comments=[held()],
                                                          col=board.IN_PROGRESS)
    real = h.sh

    def sh(argv):
        out = real(argv)
        if argv[3:4] == ['DELETE']:
            h.block((PTW, 748), (TS, 9))
        return out
    r = Resumes(monkeypatch)
    assert B.check(PTW, 748, gql=h.gql, sh=sh)['state'] == 'held'
    assert 'again' in B.unlabeled(PTW, 748, 'own-late', gql=h.gql)  # its own late event: the label is on
    h.items[(PTW, 748)]['labels'] = []
    assert 'by hand' in B.unlabeled(PTW, 748, 'his', gql=h.gql) and r.calls == [('p4', PTW, 748)]


# neighbor: the DELETE raises but the label is gone: the own event comes, and it is hidden
def test_a_delete_that_raises_but_took_keeps_the_record(monkeypatch):
    h = Hub().add(TS, 203, state='CLOSED').add(PTW, 748, labels=['blocked'], comments=[held()],
                                                col=board.IN_PROGRESS)
    real = h.sh

    def sh(argv):
        out = real(argv)
        if argv[3:4] == ['DELETE']:
            raise RuntimeError('502 after the change')
        return out
    r = Resumes(monkeypatch)
    assert B.check(PTW, 748, gql=h.gql, sh=sh)['state'] == 'lifted'
    assert 'own lift' in B.unlabeled(PTW, 748, 'own', gql=h.gql) and r.calls == [('p4', PTW, 748)]


# -- Codex on PR #468, finding 2: the unblock launch keeps the override ---------------------------

@pytest.mark.parametrize('manual,allow', [(False, []), (True, [f'{TS}#97'])])
def test_the_resume_launch_allows_only_the_blockers_open_at_a_removal_by_hand(monkeypatch, tmp_path, manual, allow):
    from tangentswarm import brief, p6launch
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path)
    monkeypatch.setattr(p6launch, 'spooled', lambda: set())
    got = []
    monkeypatch.setattr(p6launch, 'queue', lambda repo, n, title, **kw: got.append((repo, n, kw['by'], kw['allow'])))
    B._resume_p6(TS, 468, ITEM, 'T', manual=manual, has_worker=lambda *a: False, revive=pytest.fail,
                 opened=lambda r, x: [f'{r}#97'] if (r, x) == (TS, 465) else pytest.fail('wrong issue'))
    assert got == [(TS, 465, p6launch.UNBLOCKED, allow)]  # a lift overrides nothing


def test_resume_worker_says_manual_only_for_a_removal_by_hand(monkeypatch):
    r = Resumes(monkeypatch)
    B.resume_worker(TS, 468, {}, 'x', 'blocked-lift:a:b:c')
    B.resume_worker(TS, 468, {}, 'x', 'blocked-unlabel:a:s:c')
    assert r.manual == [False, True]


# Codex on PR #468 (round 2): the override is only for the blockers he overrode
@pytest.mark.parametrize('deps,allow,starts', [
    ([97], [], False),                     # a lift, a blocker open again: held
    ([97], [f'{TS}#97'], True),            # his override of #97: starts
    ([97, 96], [f'{TS}#97'], False),       # a new blocker #96 after his override: held
    ([], [], True),                        # no blocker: starts
])
def test_the_launch_check_holds_any_blocker_not_overridden(tmp_path, monkeypatch, deps, allow, starts):
    from test_blockers import Gh, issue
    from test_p6launch import World
    from tangentswarm import blockers, p6launch as L
    monkeypatch.setattr(blockers, '_gh', Gh({f'{TS}#98': [issue(d) for d in deps]}))
    w = World(tmp_path)
    if starts:
        w.launcher(by=L.UNBLOCKED, allow=allow).run()
        assert w.starts
    else:
        with pytest.raises(blockers.Blocked):
            w.launcher(by=L.UNBLOCKED, allow=allow).run()
        assert w.starts == []


def test_the_allow_list_goes_through_the_spool_and_the_held_queue(monkeypatch):
    from tangentswarm import p6launch as L
    sent = []
    L.queue(TS, 98, 't', by=L.UNBLOCKED, allow=[f'{TS}#97'], submit=lambda op, cwd, **kw: sent.append(kw) or {'queued': 1})
    assert sent[0]['allow'] == [f'{TS}#97'] and sent[0]['by'] == L.UNBLOCKED
    made = []

    class Lz:
        agent = None

        def __init__(self, repo, n, title, **kw):
            made.append(kw)

        def run(self):
            return []
    L.execute(dict(sent[0], repo=TS, issue=98), launcher=Lz)
    assert made[0]['allow'] == [f'{TS}#97']
    L.hold(TS, 98, 't', why='cap', by=L.UNBLOCKED, allow=[f'{TS}#97'])
    assert L.held()[L._held_key(TS, 98)]['allow'] == [f'{TS}#97']


@pytest.mark.parametrize('err', ['deferred', 'failed'])
def test_an_unblock_launch_that_does_not_start_wakes_swarmbot(monkeypatch, err):
    from tangentswarm import p6launch as L

    class Lz:
        agent = None

        def __init__(self, *a, **k):
            pass

        def run(self):
            raise (L.Deferred('no memory') if err == 'deferred' else RuntimeError('boom'))
    woke = []
    monkeypatch.setattr(W, 'wake_exception', lambda n, why, **k: woke.append((n, k.get('key'))) or 'sent')
    L.execute({'repo': TS, 'issue': 465, 'title': 't', 'by': L.UNBLOCKED}, launcher=Lz, tell=pytest.fail)
    assert woke == [(465, f'launch:{TS}#465')]
