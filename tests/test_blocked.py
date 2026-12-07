"""tangentswarm #245: the `blocked` label holds a merge until the named blocker closes.
Every GitHub call is a fake: no network."""
import time

import pytest

from tangentswarm import blocked as B, board, p6merge, readymerge as R, webhook as W

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'


class Hub:
    """A fake GitHub: items keyed by (repo, n) with state, labels and comments. gql answers
    ITEM_Q and SEARCH_Q; sh runs the gh calls of blocked.py on the items."""

    def __init__(self):
        self.items, self.calls, self.fail, self.before = {}, [], set(), {}
        self.cid = 0

    def add(self, repo, n, state='OPEN', labels=(), comments=()):
        self.items[(repo, n)] = {'state': state, 'labels': list(labels), 'comments': []}
        for body in comments:
            self.comment(repo, n, body)
        return self

    def comment(self, repo, n, body):
        self.cid += 1
        self.items[(repo, n)]['comments'].append({'id': f'C{self.cid}', 'body': body, 'createdAt': str(self.cid)})

    def node(self, repo, n):
        it = self.items.get((repo, n))
        if it is None:
            return None
        return {'__typename': 'PullRequest', 'state': it['state'], 'headRefOid': 'h' * 40,
                'labels': {'nodes': [{'name': x} for x in it['labels']]},
                'comments': {'nodes': list(it['comments'])}}

    def gql(self, query, **v):
        q = query
        if 'search(' in q:
            self.search = v['q']
            nodes = [dict(self.node(r, n), number=n, repository={'nameWithOwner': r})
                     for (r, n), it in self.items.items()
                     if it['state'] == 'OPEN' and B.LABEL in it['labels'] and f"repo:{r}" in v['q']]
            return {'search': {'nodes': nodes}}
        repo = f"{v['owner']}/{v['name']}"
        hook = self.before.pop((repo, v['n']), None)
        if hook:  # a change between two reads (interleaving tests)
            hook()
        return {'repository': {'issueOrPullRequest': self.node(repo, v['n'])}}

    def sh(self, argv):
        self.calls.append(argv)
        key = tuple(argv[:4])
        if key in self.fail:
            raise RuntimeError('boom')
        if argv[:3] == ['gh', 'label', 'create']:
            return ''
        path = argv[4]
        parts = path.split('/')
        repo, n = f"{parts[1]}/{parts[2]}", int(parts[4])
        it = self.items[(repo, n)]
        if argv[3] == 'POST' and parts[5] == 'comments':
            self.comment(repo, n, argv[6][len('body='):])
        elif argv[3] == 'POST' and parts[5] == 'labels':
            it['labels'].append(argv[6].split('=', 1)[1])
        elif argv[3] == 'DELETE':
            it['labels'].remove(parts[6])
        return ''

    def bodies(self, repo, n):
        return [c['body'] for c in self.items[(repo, n)]['comments']]


class Waker:
    def __init__(self):
        self.calls = []

    def __call__(self, repo, n, blockers, head, key):
        self.calls.append((repo, n, tuple(blockers), key))
        return 'woke the bot'


def held(blocker=f'{TS}#203', reason='CI gate'):
    return B.hold_body([B.parse_ref(blocker)], reason)


# -- parsing -----------------------------------------------------------------------------------

def test_blocked_by_lines_are_read_repo_qualified_without_repeats():
    body = "x\nBlocked by: tangentcode/tangentswarm#203\n- Blocked by: tangentcode/platform#5\nBlocked by: tangentcode/tangentswarm#203"
    assert B.blockers_in(body) == [(TS, 203), (PTW, 5)]
    assert B.blockers_in('blocked by #203') == []  # a bare number names no repo


def test_the_latest_hold_comment_names_the_blockers_and_a_later_lift_marks_it_lifted():
    c = [{'body': held(f'{TS}#1')}, {'body': held(f'{TS}#2')}]
    assert B.hold_state(c)[0] == [(TS, 2)] and B.hold_state(c)[2] is False
    lift = {'body': B.lift_body([(TS, 2)], {(TS, 2): 'MERGED'})}
    assert B.hold_state(c + [lift])[2] is True
    assert B.hold_state(c + [lift, {'body': held(f'{TS}#3')}])[:3:2] == ([(TS, 3)], False)  # a new hold after a lift


def test_the_hold_comment_has_the_machine_line_and_the_reason_and_is_not_a_worker_status():
    body = held()
    assert 'Blocked by: tangentcode/tangentswarm#203' in body and 'Reason: CI gate' in body
    assert W.worker_status(body) is None and W.ours(body)  # never read as BLOCKED, never relayed


def test_the_label_description_points_to_the_comment_and_fits_github():
    assert 'Blocked by:' in B.DESCRIPTION and len(B.DESCRIPTION) <= 100


# -- hold --------------------------------------------------------------------------------------

def test_hold_posts_the_comment_before_the_label_and_confirms_the_label():
    h = Hub().add(PTW, 748)
    note = B.hold(PTW, 748, [f'{TS}#203'], 'Merging first leaves PRs with manual-dispatch CI only.', gql=h.gql, sh=h.sh)
    assert 'held' in note
    kinds = [c[2] if c[1] == 'label' else c[4].rsplit('/', 1)[-1] for c in h.calls]
    assert kinds == ['create', 'comments', 'labels']
    assert h.items[(PTW, 748)]['labels'] == ['blocked']
    assert B.blockers_in(h.bodies(PTW, 748)[0]) == [(TS, 203)]


@pytest.mark.parametrize('by,reason', [([], 'x'), ([f'{TS}#1'], ' '), (['tangentswarm#1'], 'x'), ([f'{PTW}#748'], 'x')])
def test_hold_refuses_a_wrong_input_with_no_side_effect(by, reason):
    h = Hub().add(PTW, 748)
    with pytest.raises(B.HoldError):
        B.hold(PTW, 748, by, reason, gql=h.gql, sh=h.sh)
    assert h.calls == []


def test_a_label_that_did_not_stick_is_an_error_not_a_hold():
    h = Hub().add(PTW, 748)
    h.sh_real = h.sh
    h.sh = lambda argv: '' if argv[-1] == 'labels[]=blocked' else h.sh_real(argv)
    with pytest.raises(B.HoldError, match='label is not on it'):
        B.hold(PTW, 748, [f'{TS}#203'], 'r', gql=h.gql, sh=h.sh)


# -- check and lift ------------------------------------------------------------------------------

def test_an_open_blocker_keeps_the_hold_with_no_side_effect():
    h = Hub().add(TS, 203).add(PTW, 748, labels=['blocked'], comments=[held()])
    w = Waker()
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'held' and h.calls == [] and w.calls == []


@pytest.mark.parametrize('state', ['MERGED', 'CLOSED'])
def test_a_closed_or_merged_blocker_lifts_the_hold_comment_label_wake(state):
    h = Hub().add(TS, 203, state=state).add(PTW, 748, labels=['blocked', 'x'], comments=[held()])
    w = Waker()
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'lifted', r
    assert h.items[(PTW, 748)]['labels'] == ['x']
    assert 'Hold lifted' in h.bodies(PTW, 748)[-1] and f'is {state.lower()}' in h.bodies(PTW, 748)[-1]
    assert [c[:2] for c in w.calls] == [(PTW, 748)]


def test_every_blocker_must_close():
    two = B.hold_body([(TS, 203), (PTW, 9)], 'both')
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 9).add(PTW, 748, labels=['blocked'], comments=[two])
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())['state'] == 'held'


def test_an_unreadable_blocker_keeps_the_hold():
    h = Hub().add(PTW, 748, labels=['blocked'], comments=[held(f'{TS}#999')])
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())
    assert r['state'] == 'held' and 'not readable' in r['why']


def test_a_label_with_no_blocked_by_comment_is_left_alone():
    h = Hub().add(PTW, 748, labels=['blocked'], comments=['held for reasons'])
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())['state'] == 'held' and h.calls == []


def test_a_newer_hold_comment_replaces_the_older_blocker():
    h = Hub().add(TS, 1, state='MERGED').add(TS, 2).add(PTW, 748, labels=['blocked'],
                                                         comments=[held(f'{TS}#1'), held(f'{TS}#2')])
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())['state'] == 'held'


# class 4: the same number in two repos
def test_the_same_number_in_another_repo_is_not_the_blocker():
    h = Hub().add(TS, 5, state='MERGED').add(PTW, 5).add(PTW, 748, labels=['blocked'], comments=[held(f'{PTW}#5')])
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())['state'] == 'held'
    assert B.sweep(gql=h.gql, sh=h.sh, repos=[PTW, TS], blocker=f'{TS}#5', wake=Waker()) == []


# class 3: a failed step records no success, and the next pass finishes it
def test_a_failed_label_removal_is_no_lift_and_the_next_pass_finishes_it_without_a_second_comment():
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 748, labels=['blocked'], comments=[held()])
    h.fail.add(('gh', 'api', '-X', 'DELETE'))
    w = Waker()
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'error' and w.calls == [] and h.items[(PTW, 748)]['labels'] == ['blocked']
    h.fail.clear()
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'lifted' and h.items[(PTW, 748)]['labels'] == []
    assert sum('Hold lifted' in b for b in h.bodies(PTW, 748)) == 1 and len(w.calls) == 1


def test_a_failed_lift_comment_leaves_the_label_on():
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 748, labels=['blocked'], comments=[held()])
    h.fail.add(('gh', 'api', '-X', 'POST'))
    with pytest.raises(RuntimeError):
        B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())
    assert h.items[(PTW, 748)]['labels'] == ['blocked']


# class 1: the label changes between the read and the action
def test_a_label_taken_off_by_hand_before_the_delete_is_not_deleted_again():
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 748, labels=['blocked'], comments=[held()])
    seen = []

    def gql(q, **v):
        if v.get('n') == 748 and 'search(' not in q:
            seen.append(1)
            if len(seen) == 2:  # after the first read, before the delete
                h.items[(PTW, 748)]['labels'].clear()
        return h.gql(q, **v)
    w = Waker()
    r = B.check(PTW, 748, gql=gql, sh=h.sh, wake=w)
    assert r['state'] == 'lifted' and not any(c[3] == 'DELETE' for c in h.calls if len(c) > 3)
    assert len(w.calls) == 1


# classes 2 and 5: the same close event twice (webhook and daemon)
def test_a_second_check_after_a_lift_does_nothing():
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 748, labels=['blocked'], comments=[held()])
    w = Waker()
    B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    n = len(h.calls)
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)['state'] == 'no-hold'
    assert len(h.calls) == n and len(w.calls) == 1


def test_the_wake_is_sent_once_per_hold_and_falls_back_to_swarmbot(monkeypatch):
    from tangentswarm import alerts
    monkeypatch.setattr(alerts, 'owner_bot', lambda repo: {'name': 'MethBot', 'default': True})
    posts, falls = [], []
    note = B.wake_owner(TS, 7, [(TS, 1)], 'h', 'k1', post=lambda p: posts.append(p) or False,
                        fallback=lambda: falls.append(1) or 'woke swarmbot')
    assert note == 'woke swarmbot' and posts[0]['event'] == 'unblocked' and posts[0]['blockers'] == [f'{TS}#1']
    assert B.wake_owner(TS, 7, [(TS, 1)], 'h', 'k1', post=posts.append, fallback=falls.append) == 'the bot was woken before'
    assert len(posts) == 1 and falls == [1]
    assert B.wake_owner(TS, 7, [(TS, 1)], 'h', 'k2', post=lambda p: True) == 'woke MethBot'


def test_sweep_checks_only_the_swarm_repos_and_one_failure_does_not_stop_the_rest():
    h = Hub().add(TS, 203, state='MERGED')
    h.add(PTW, 1, labels=['blocked'], comments=[held()]).add(TS, 2, labels=['blocked'], comments=[held()])
    h.add('other/repo', 3, labels=['blocked'], comments=[held()])
    h.before[(PTW, 1)] = lambda: (_ for _ in ()).throw(RuntimeError('read failed'))
    rs = B.sweep(gql=h.gql, sh=h.sh, repos=[PTW, TS], wake=Waker())
    assert 'other/repo' not in h.search
    assert sorted((r['repo'], r['n'], r['state']) for r in rs) == [(PTW, 1, 'error'), (TS, 2, 'lifted')]


# -- the gates ----------------------------------------------------------------------------------

def _labels(*names):
    return {'nodes': [{'name': x} for x in names]}


def test_ready_merge_refuses_a_blocked_pr():
    S = 's' * 40
    R.note_staged(PTW, 7, S, board.READY)
    calls = []
    pr = {'number': 7, 'state': 'OPEN', 'isDraft': False, 'baseRefName': 'main', 'headRefOid': S,
          'headRefName': 'f', 'headRepository': {'nameWithOwner': PTW}, 'mergeable': 'MERGEABLE',
          'labels': _labels('Blocked')}

    class Ex:
        g = {}

        def card_direct(self, n, repo=None):
            return 'I7', board.READY
    m = R.ReadyMerge(PTW, 7, head=S, gql=lambda q, **v: {'repository': {'p': pr}}, sh=calls.append, ex=Ex(),
                     sleep=lambda s: None)
    res = m.run()
    assert res['state'] == 'refused' and 'blocked' in res['why'] and calls == []
    assert 'labels(' in R.FIELDS


def test_the_p6_merge_check_names_the_blocked_label():
    pr = {'state': 'OPEN', 'isDraft': False, 'baseRefName': 'main', 'headRefOid': 'x', 'labels': _labels('blocked')}
    assert any('blocked label' in w for w in p6merge.problems(pr, 'x'))
    assert 'labels(' in p6merge.FIELDS


def test_the_flow_leaves_a_blocked_pr_out_of_its_columns_like_a_parked_one(monkeypatch):
    from tangentswarm import flow, tick

    def p(n, own, labels=()):
        return dict(number=n, state='OPEN', parked=False, col=board.READY, own_labels=own, labels=list(labels))
    prs = {1: p(1, ['blocked']), 2: p(2, []), 3: p(3, [], ['blocked'])}  # 3: only its closing issue is labeled
    monkeypatch.setattr(tick, 'board_prs_open', lambda g, stale_ok=False: prs)
    f = flow.Flow.__new__(flow.Flow)
    f.g, f.stale_ok = {'gql': None}, False
    _, cols = f.columns()
    assert [q['number'] for q in cols[board.READY]] == [2, 3]


# -- the webhook and the daemon -----------------------------------------------------------------

@pytest.mark.parametrize('event,payload', [
    ('pull_request', {'action': 'closed', 'pull_request': {'number': 203, 'merged': True, 'base': {'ref': 'main'},
                                                           'head': {'sha': 'a' * 40, 'ref': 'b'}}}),
    ('pull_request', {'action': 'closed', 'pull_request': {'number': 203, 'merged': False, 'base': {'ref': 'main'}}}),
    ('issues', {'action': 'closed', 'issue': {'number': 203, 'state_reason': 'completed'}}),
])
def test_a_close_in_a_swarm_repo_pokes_the_sweep_and_keeps_the_actions(event, payload):
    assert B.poked_at() == 0.0
    plain = W.classify(event, dict(payload, repository={'full_name': TS}), poke=False)
    assert B.poked_at() == 0.0  # the Meth Lab replay never pokes
    acts = W.classify(event, dict(payload, repository={'full_name': TS}))
    assert B.poked_at() > 0 and [a.kind for a in acts] == [a.kind for a in plain]


def test_no_poke_for_a_non_swarm_repo_or_an_open_event():
    pr = {'number': 1, 'base': {'ref': 'main'}}
    W.classify('pull_request', {'action': 'closed', 'pull_request': pr, 'repository': {'full_name': 'x/y'}})
    W.classify('pull_request', {'action': 'opened', 'pull_request': pr, 'repository': {'full_name': TS}})
    assert B.poked_at() == 0.0


def test_the_daemon_sweeps_every_sweep_every_seconds():
    from tangentswarm import promoted
    pm = promoted.Promoter.__new__(promoted.Promoter)
    runs, t0 = [], time.time() - 10 * B.SWEEP_EVERY
    pm.retry_blocked(now=t0, sweep=lambda: runs.append(1) or [])
    pm.retry_blocked(now=t0 + B.SWEEP_EVERY - 1, sweep=lambda: runs.append(1) or [])
    pm.retry_blocked(now=t0 + B.SWEEP_EVERY, sweep=lambda: runs.append(1) or [])
    assert runs == [1, 1]
    B.poke()  # a close event: the sweep runs at once, before SWEEP_EVERY
    now = time.time()
    pm.retry_blocked(now=now, sweep=lambda: runs.append(1) or [])
    assert runs == [1, 1, 1]
    pm.retry_blocked(now=now + 1, sweep=lambda: runs.append(1) or [])
    assert runs == [1, 1, 1]  # one poke, one sweep


# -- Codex on PR #302: a new hold during the check, and a wake lost after the removal ------------

def test_a_new_hold_posted_while_the_blockers_are_read_is_not_lifted():
    h = Hub().add(TS, 203, state='MERGED').add(TS, 9).add(PTW, 748, labels=['blocked'], comments=[held()])
    h.before[(TS, 203)] = lambda: h.comment(PTW, 748, held(f'{TS}#9'))  # the blocker read
    w = Waker()
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'held' and 'changed' in r['why']
    assert h.items[(PTW, 748)]['labels'] == ['blocked'] and w.calls == [] and h.calls == []
    assert not list(B.wake_dir().glob('*.json')) if B.wake_dir().is_dir() else True


def test_a_new_hold_just_before_the_removal_gets_its_label_back_and_no_wake():
    h = Hub().add(TS, 203, state='MERGED').add(TS, 9).add(PTW, 748, labels=['blocked'], comments=[held()])
    real = h.sh

    def sh(argv):
        out = real(argv)
        if argv[3] == 'DELETE':
            h.comment(PTW, 748, held(f'{TS}#9'))  # posted after our read, before the label went
        return out
    w = Waker()
    r = B.check(PTW, 748, gql=h.gql, sh=sh, wake=w)
    assert r['state'] == 'held' and h.items[(PTW, 748)]['labels'] == ['blocked'] and w.calls == []
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)['state'] == 'held'  # #9 is open
    assert B.retry_wakes(gql=h.gql, wake=w) == [] and w.calls == []


def test_hold_takes_the_same_lock_as_check(monkeypatch):
    import contextlib
    from tangentswarm import alerts
    keys = []
    real = alerts.once_lock

    @contextlib.contextmanager
    def lock(key):
        keys.append(key)
        with real(key):
            yield
    monkeypatch.setattr(alerts, 'once_lock', lock)
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 748)
    B.hold(PTW, 748, [f'{TS}#203'], 'r', gql=h.gql, sh=h.sh)
    B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())
    assert keys[0] == f'blocked-check:{PTW}#748' and keys.count(keys[0]) == 2


@pytest.mark.parametrize('fail', ['wake', 'read'])
def test_a_failure_after_the_label_removal_keeps_the_wake_and_the_next_sweep_sends_it_once(fail):
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 748, labels=['blocked'], comments=[held()])
    w = Waker()
    if fail == 'wake':
        def bad(*a):
            raise RuntimeError('POST failed')
        with pytest.raises(RuntimeError):
            B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=bad)
    else:
        real = h.sh

        def sh(argv):
            out = real(argv)
            if argv[3] == 'DELETE':
                h.before[(PTW, 748)] = lambda: (_ for _ in ()).throw(RuntimeError('graphql 502'))
            return out
        with pytest.raises(RuntimeError):
            B.check(PTW, 748, gql=h.gql, sh=sh, wake=w)
    assert h.items[(PTW, 748)]['labels'] == [] and len(list(B.wake_dir().glob('*.json'))) == 1
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)['state'] == 'no-hold'
    B.sweep(gql=h.gql, sh=h.sh, repos=[PTW, TS], wake=w)  # no labeled item: the kept wake goes
    B.sweep(gql=h.gql, sh=h.sh, repos=[PTW, TS], wake=w)
    assert [c[:2] for c in w.calls] == [(PTW, 748)] and not list(B.wake_dir().glob('*.json'))


def test_a_kept_wake_of_a_closed_item_is_dropped():
    h = Hub().add(PTW, 748, state='CLOSED')
    B.keep_wake(PTW, 748, [(TS, 203)], 'h', 'blocked-lift:x#1:C1')
    w = Waker()
    assert 'dropped' in B.retry_wakes(gql=h.gql, wake=w)[0] and w.calls == []


@pytest.mark.parametrize('case', ['send', 'closed', 'new-hold'])
def test_a_dry_sweep_neither_sends_nor_drops_a_kept_wake(case):
    """Codex on PR #302: every path of retry_wakes only reports in a dry run."""
    h = Hub().add(TS, 9)
    h.add(PTW, 748, state='CLOSED' if case == 'closed' else 'OPEN', comments=[held()])
    old = h.items[(PTW, 748)]['comments'][0]['id']
    if case == 'new-hold':
        h.comment(PTW, 748, held(f'{TS}#9'))
        h.items[(PTW, 748)]['labels'].append('blocked')
    B.keep_wake(PTW, 748, [(TS, 203)], 'h', f'blocked-lift:{PTW}#748:{old}')
    w = Waker()
    rs = B.sweep(gql=h.gql, sh=h.sh, repos=[PTW, TS], wake=w, dry=True, out=lambda line: None)
    notes = B.retry_wakes(gql=h.gql, wake=w, dry=True)
    assert w.calls == [] and h.calls == [] and len(list(B.wake_dir().glob('*.json'))) == 1
    assert 'would be' in notes[0] and all(r['state'] != 'lifted' or 'would' in r['why'] for r in rs)
    B.retry_wakes(gql=h.gql, wake=w)  # the real run still acts
    assert len(w.calls) == (1 if case == 'send' else 0) and not list(B.wake_dir().glob('*.json'))


def test_a_kept_wake_is_not_sent_while_a_new_hold_has_its_comment_but_not_yet_its_label():
    """Codex on PR #302: hold() posts the comment, then the label. A retry in between must not
    send the old hold's wake: the latest hold is a new one."""
    h = Hub().add(TS, 9).add(PTW, 748, comments=[held()])
    old = h.items[(PTW, 748)]['comments'][0]['id']
    key = f'blocked-lift:{PTW}#748:{old}'
    B.keep_wake(PTW, 748, [(TS, 203)], 'h', key)
    h.comment(PTW, 748, held(f'{TS}#9'))  # the new hold's comment; its label is not on yet
    w = Waker()
    notes = B.retry_wakes(gql=h.gql, wake=w)
    assert w.calls == [] and 'new hold' in notes[0] and not list(B.wake_dir().glob('*.json'))


def test_a_kept_wake_waits_for_the_items_lock(monkeypatch):
    import contextlib
    from tangentswarm import alerts
    keys = []
    real = alerts.once_lock

    @contextlib.contextmanager
    def lock(key):
        keys.append(key)
        with real(key):
            yield
    monkeypatch.setattr(alerts, 'once_lock', lock)
    h = Hub().add(PTW, 748, comments=[held()])
    old = h.items[(PTW, 748)]['comments'][0]['id']
    B.keep_wake(PTW, 748, [(TS, 203)], 'h', f'blocked-lift:{PTW}#748:{old}')
    w = Waker()
    B.retry_wakes(gql=h.gql, wake=w)
    assert keys[0] == f'blocked-check:{PTW}#748' and len(w.calls) == 1  # same hold, no label: sent
