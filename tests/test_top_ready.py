"""tangentswarm #146 (Michal 2026-11-18 2:09-2:18 PM ET): the fill deals only with the top Ready
PR, updates it onto main after every merge and runs its tests again, fixes it in place (never
In Progress), and tells Michal at once when the flow stalls. No network: GitHub, the workflow
runs, the workers and the webhooks are fakes; the git repos are local."""
import subprocess

import pytest

from tangentswarm import ghretry
from tangentswarm import advance as A, board, flow, stall, webhook as W

from test_advance import CascadeGate, pr
from test_premerge import card, make, remote, run
from test_webhook import Fake, codex_pr

pytestmark = pytest.mark.usefixtures('staging_floor')  # tangentswarm #321: Staging target 2, conftest.py

RD, ST, HR, IP = board.READY, board.STAGING, board.HUMAN_REVIEW, board.IN_PROGRESS
GREEN = [{'name': 'rs.yml', 'status': 'completed', 'conclusion': 'success'}]
RUNNING = [{'name': 'rs.yml', 'status': 'in_progress', 'conclusion': None}]
RED = [{'name': 'rs.yml', 'status': 'completed', 'conclusion': 'failure'}]


# -- 2. update the top Ready PR onto main and run its tests again ---------------------------------

@pytest.fixture
def ci(monkeypatch):
    """The tip tests on, with fake workflow runs: runs[tip] is what the check-run read sees."""
    monkeypatch.setattr(flow, 'PREMERGE_TESTS', ('rs.yml',))
    state = dict(dispatched=[], runs={}, default=RUNNING)

    def install(f):
        f.g['dispatch_tests'] = lambda ref: state['dispatched'].append(ref) or []
        f.g['tip_runs'] = lambda tip: state['runs'].get(tip, state['default'])
        return f
    state['install'] = install
    return state


def test_the_top_pr_moves_up_only_when_its_tests_pass_on_its_update_onto_main(world, ci):
    w, s, h, origin = world
    f, sent = make(world)
    ci['install'](f)
    p9 = card(9, RD, h['z'])
    cols = {HR: [card(1, HR, h['hr1'])], RD: [p9]}
    tip = f.premerge(cols, s)[9]
    assert ci['dispatched'] == ['b9-premerge'] and tip == remote(s, origin, 'b9-premerge')
    assert p9['own_labels'] == ['pre-merging']  # something is happening to it (Michal 2:18 PM ET)
    assert 'its tests run on b9-premerge' in f.blocked[9]
    # the next pass: the tests still run; no second dispatch, no pull
    f2, _ = make(world)
    ci['install'](f2)
    assert f2.pull_batch({}, cols, s, room=2) == []
    assert ci['dispatched'] == ['b9-premerge']
    assert any(n.startswith('#9 is next in the pick order: it is being updated onto main') for n in f2.notes)
    # green: merge-ready, and it moves up
    ci['runs'][tip] = GREEN
    f3, _ = make(world)
    ci['install'](f3)
    assert [p['number'] for p in f3.pull_batch({}, cols, s, room=2)] == [9]
    assert flow.load_premerge()['9']['tested'] == tip and (9, 'add', ['merge-ready']) in flow.LABELS_WRITTEN
    # a green tip is never read again
    f4, _ = make(world)
    f4.g['tip_runs'] = lambda t: pytest.fail('a tested tip is not read again')
    assert f4.tip_tests(p9, tip) is None


def test_a_merge_into_main_updates_the_top_pr_onto_the_new_main_and_tests_it_again(world, ci):
    """Michal 2026-11-18 2:16 PM ET: "rebased onto main ... preemptively as we merge things".
    The #547 branch was two days old and never tested with #543: after a merge, the kept tip
    is not enough; the top PR's preview branch is rebuilt on the new main and its tests run again."""
    w, s, h, origin = world
    f, _ = make(world)
    ci['install'](f)
    ci['default'] = GREEN
    p9 = card(9, RD, h['z'])
    v1 = f.premerge({RD: [p9]}, s)[9]
    f.premerge({RD: [p9]}, s)  # read green
    assert flow.load_premerge()['9']['tested'] == v1
    # #543 merges into main
    run(w, 'checkout', '-q', 'main')
    (w / 'm.txt').write_text('543\n')
    run(w, 'add', '.')
    run(w, 'commit', '-qm', 'merge #543')
    s.main = run(w, 'rev-parse', 'HEAD')
    ci['default'] = RUNNING
    f2, _ = make(world)
    ci['install'](f2)
    v2 = f2.premerge({RD: [p9]}, s)[9]
    assert v2 != v1 and remote(s, origin, 'b9-premerge') == v2  # tangentswarm #172: the same branch
    assert subprocess.run(['git', '--git-dir', s.dir, 'merge-base', '--is-ancestor', s.main, v2]).returncode == 0
    assert ci['dispatched'] == ['b9-premerge', 'b9-premerge'] and p9['own_labels'] == ['pre-merging']


def test_failing_tests_after_the_update_are_fixed_in_place(world, ci):
    w, s, h, origin = world
    f, sent = make(world)
    ci['install'](f)
    ci['default'] = RED
    p9 = card(9, RD, h['z'])
    f.premerge({RD: [p9]}, s)
    f2, sent2 = make(world)
    ci['install'](f2)
    f2.premerge({RD: [p9]}, s)
    assert flow.fixing(9) and flow.load_fixes()['9']['kind'] == 'tests'
    assert len(sent2) == 1 and sent2[0][2] is True and 'stays in Ready' in sent2[0][1]
    assert '"rs.yml" failure' in sent2[0][1] and p9['own_labels'] == ['pre-merging']
    f2.premerge({RD: [p9]}, s)
    assert len(sent2) == 1  # once per failed tip


def test_a_green_subset_of_the_workflows_is_not_a_pass(world, ci, monkeypatch):
    """Codex on PR #147: rs.yml green while mna.yml has not reported yet is not tested."""
    monkeypatch.setattr(flow, 'PREMERGE_TESTS', ('rs.yml', 'mna.yml'))
    w, s, h, origin = world
    f, _ = make(world)
    ci['install'](f)
    ci['default'] = GREEN + [{'name': 'other.yml', 'status': 'completed', 'conclusion': 'success'}]
    p9 = card(9, RD, h['z'])
    tip = f.premerge({RD: [p9]}, s)[9]
    f2, _ = make(world)
    ci['install'](f2)
    assert 'mna.yml not reported yet' in f2.tip_tests(p9, tip)
    assert 'tested' not in flow.load_premerge()['9']
    ci['default'] = GREEN + [{'name': 'mna.yml', 'status': 'completed', 'conclusion': 'success'}]
    f3, _ = make(world)
    ci['install'](f3)
    assert f3.tip_tests(p9, tip) is None and flow.load_premerge()['9']['tested'] == tip


def _fake_runs(monkeypatch, pages):
    """proc.sh answers each gh api path from pages (path -> workflow_runs); the paths read are returned."""
    import json
    from tangentswarm import proc
    from types import SimpleNamespace as NS
    seen = []

    def sh(*a, **k):
        assert a[:2] == ('gh', 'api'), a
        seen.append(a[2])
        if a[2] not in pages:
            return NS(returncode=1, stdout='', stderr=f'HTTP 404: {a[2]}')
        return NS(returncode=0, stdout=json.dumps({'workflow_runs': pages[a[2]]}), stderr='')
    monkeypatch.setattr(proc, 'sh', sh)
    return seen


def _wf(wf):
    return f'repos/{flow.REPO}/actions/workflows/{wf}/runs?per_page=100'


def _sha(tip):
    return f'repos/{flow.REPO}/actions/runs?head_sha={tip}&per_page=100'


def _run(i, wf, tip, status='completed', conclusion='success', at='2026-12-02T17:28:05Z'):
    return dict(id=i, path=f'.github/workflows/{wf}', head_sha=tip, status=status, conclusion=conclusion,
                created_at=at, event='workflow_dispatch')


def test_tip_runs_reads_the_latest_run_of_each_workflow(monkeypatch):
    tip = 't' * 40
    seen = _fake_runs(monkeypatch, {
        _wf('rs.yml'): [], _wf('mna.yml'): [],
        _sha(tip): [_run(3, 'rs.yml', tip, conclusion='failure', at='2026-12-02T17:30:00Z'),
                    _run(2, 'rs.yml', tip, at='2026-12-02T17:20:00Z'),
                    _run(1, 'mna.yml', tip, status='queued', conclusion=None)]})
    assert flow.REAL_TIP_RUNS(tip, workflows=('rs.yml', 'mna.yml')) == [
        dict(name='rs.yml', status='completed', conclusion='failure'),
        dict(name='mna.yml', status='queued', conclusion=None)]
    assert seen == [_wf('rs.yml'), _wf('mna.yml'), _sha(tip)]


def test_tip_runs_finds_dispatch_runs_the_head_sha_filter_misses(monkeypatch):
    """tangentswarm #186: platform #665 (93c7c67d): rs.yml and mna.yml ran as workflow_dispatch and
    passed, but the head_sha query gave 0 runs, so the cascade said they had not reported yet."""
    tip, other = '93c7c67d' + 'a' * 32, 'b' * 40
    _fake_runs(monkeypatch, {
        _wf('rs.yml'): [_run(9, 'rs.yml', other, conclusion='failure', at='2026-12-02T17:40:00Z'),
                        _run(5, 'rs.yml', tip)],
        _wf('mna.yml'): [_run(6, 'mna.yml', tip, at='2026-12-02T17:28:07Z')],
        _sha(tip): []})
    assert flow.REAL_TIP_RUNS(tip, workflows=('rs.yml', 'mna.yml')) == [
        dict(name='mna.yml', status='completed', conclusion='success'),
        dict(name='rs.yml', status='completed', conclusion='success')]


def test_tip_runs_prefers_the_workflow_list_copy_of_a_run(monkeypatch):
    """The head_sha copy of a run can be stale (still in progress): the workflow list copy wins."""
    tip = 'c' * 40
    _fake_runs(monkeypatch, {
        _wf('rs.yml'): [_run(5, 'rs.yml', tip)],
        _sha(tip): [_run(5, 'rs.yml', tip, status='in_progress', conclusion=None)]})
    assert flow.REAL_TIP_RUNS(tip, workflows=('rs.yml',)) == [dict(name='rs.yml', status='completed', conclusion='success')]


def test_tip_runs_keeps_head_sha_runs_older_than_the_workflow_list(monkeypatch):
    """A tip run pushed out of a workflow's newest 100 still comes from the head_sha query."""
    tip = 'd' * 40
    _fake_runs(monkeypatch, {
        _wf('rs.yml'): [_run(i, 'rs.yml', 'e' * 40) for i in range(100, 200)],
        _sha(tip): [_run(7, 'rs.yml', tip, conclusion='failure')]})
    assert flow.REAL_TIP_RUNS(tip, workflows=('rs.yml',)) == [dict(name='rs.yml', status='completed', conclusion='failure')]


def test_tip_runs_raises_when_a_list_cannot_be_read(monkeypatch):
    tip = 'f' * 40
    _fake_runs(monkeypatch, {_sha(tip): []})
    with pytest.raises(RuntimeError, match='workflow runs of ffffffff: HTTP 404'):
        flow.REAL_TIP_RUNS(tip, workflows=('rs.yml',))


def test_tip_runs_reads_the_premerge_workflows_by_default(monkeypatch):
    tip = 'a' * 40
    monkeypatch.setattr(flow, 'PREMERGE_TESTS', ('rs.yml', 'mna.yml'))
    seen = _fake_runs(monkeypatch, {_wf('rs.yml'): [], _wf('mna.yml'): [], _sha(tip): []})
    assert flow.REAL_TIP_RUNS(tip) == []
    assert seen == [_wf('rs.yml'), _wf('mna.yml'), _sha(tip)]


def test_tests_that_do_not_start_are_tried_again_and_block_the_pull(world, ci):
    w, s, h, origin = world
    f, _ = make(world)
    f.g['dispatch_tests'] = lambda ref: ['rs.yml: HTTP 403']
    p9 = card(9, RD, h['z'])
    assert f.pull_batch({}, {RD: [p9]}, s, room=1) == []
    assert 'its tests did not start: rs.yml: HTTP 403' in f.blocked[9]
    assert 'dispatched' not in flow.load_premerge()['9']


def test_no_tip_tests_when_none_are_set(world):
    w, s, h, origin = world
    f, _ = make(world)
    f.g['dispatch_tests'] = lambda ref: pytest.fail('no tests are set')
    p9 = card(9, RD, h['z'])
    assert [p['number'] for p in f.pull_batch({}, {RD: [p9]}, s, room=1)] == [9]


def test_only_the_top_ready_pr_is_pre_merged_whatever_the_env_says():
    assert flow.PREMERGE_AHEAD == 1


# -- 3. fixed in place: a new head keeps the card in Ready -------------------------------------------

def test_a_push_to_a_ready_pr_fixed_in_place_stays_in_ready_and_asks_codex():
    with flow.fix_update() as recs:
        recs['7'] = dict(head='a' * 40, kind='conflict')
    ex = Fake(col=RD, full=dict(codex_pr(head='e' * 40), isDraft=False))
    ex.run(W.Action('handoff', 7, args={'push': True}))
    assert not any(c[:3] == ['gh', 'project', 'item-edit'] for c in ex.calls)
    assert ex.calls.count(ghretry.comment_argv(W.REPO, 7, '@codex review')) == 1
    assert ex.cascades == [1] and any('the card stays in Ready' in d for d in ex.done)


def test_a_push_to_a_ready_pr_not_fixed_in_place_still_goes_to_auto_review():
    ex = Fake(col=RD, full=dict(codex_pr(head='e' * 40), isDraft=False))
    ex.run(W.Action('handoff', 7, args={'push': True}))
    assert ex.calls[0][-1] == board.OPTION[board.AUTO_REVIEW]


@pytest.mark.parametrize('action', [W.Action('codex', 7), W.Action('ci', 7, args={'sha': 'e' * 40})])
def test_codex_findings_or_red_ci_on_a_fix_relay_to_the_worker_and_keep_it_in_ready(monkeypatch, action):
    monkeypatch.setattr(A, 'check_runs', lambda sha, repo=None: RED)
    with flow.fix_update() as recs:
        recs['7'] = dict(head='a' * 40, kind='conflict')
    ex = Fake(col=RD, full=codex_pr(head='e' * 40, findings=True))
    ex.run(action)
    assert ex.relays and not any(c[:3] == ['gh', 'project', 'item-edit'] for c in ex.calls)
    assert any('fixed in place: the card stays in Ready' in d for d in ex.done)


# -- 4. tell Michal at once when the flow stalls --------------------------------------------------

def stalled(monkeypatch, cols, blocked=None, dry=False):
    monkeypatch.setattr(flow, 'STATE', flow.FIX_STATE.with_name('pull.json'))
    out = []
    c = A.Cascade(g=CascadeGate(), dry_run=dry, out=out.append, sleep=lambda s: None)
    c.f.blocked.update(blocked or {})
    return c, out


def test_a_blocked_top_pr_sends_one_plain_english_notice_naming_it(monkeypatch, tmp_path):
    posts = []
    stall.STALL_URL_FILE.write_text('https://example.invalid/stall\n')
    monkeypatch.setattr(W, 'post_wake', lambda payload, **k: posts.append((payload, k)) or True)
    cols = {HR: [pr(1, HR)], RD: [pr(580, RD), pr(581, RD)]}
    c, out = stalled(monkeypatch, cols, {580: 'it conflicts with main in web/x.ts'})
    text = c.stall(cols)
    assert text == ("The flow into Staging is stalled: Staging has 0 of 2. #580 (the top Ready PR) "
                    "blocks it: it conflicts with main in web/x.ts.")
    assert posts[0][0]['kind'] == 'stall' and posts[0][0]['pr'] == 580 and posts[0][0]['text'] == text
    assert posts[0][1]['url_file'] == stall.STALL_URL_FILE and posts[0][1]['background'] is False
    assert out[-1].startswith('STALL_NOTICE: ') and out[-1].endswith('(sent to the stall webhook)')
    c.stall(cols)  # the same stall: no second notice
    assert len(posts) == 1 and out[-1].endswith('(notice already sent)')
    c.stall({ST: [pr(2, ST), pr(3, ST)], RD: []})  # Staging full again
    c.stall(cols)  # a new stall: told again
    assert len(posts) == 2


def test_an_empty_ready_is_no_stall(monkeypatch):
    """tangentswarm #210: with nothing in Ready to pull, an empty Staging or Human Review is
    no stall of the flow (the work is elsewhere: In Progress, Auto Review, or done)."""
    monkeypatch.setattr(stall, 'notify', lambda *a, **k: pytest.fail('no stall'))
    c, out = stalled(monkeypatch, {HR: [], RD: []})
    assert c.stall({HR: [], RD: []}) is None


def test_no_notice_while_staging_is_full_or_a_pull_fills_it(monkeypatch):
    monkeypatch.setattr(stall, 'notify', lambda *a, **k: pytest.fail('no stall'))
    c, out = stalled(monkeypatch, {})
    assert c.stall({ST: [pr(1, ST), pr(2, ST)], RD: [pr(3, RD)]}) is None
    flow.save_pulls([dict(pr=3, head='3' * 40, branch='b3', item='I3', work='w' * 40, started=0),
                     dict(pr=4, head='4' * 40, branch='b4', item='I4', work='w' * 40, started=0)])
    assert c.stall({HR: [pr(1, HR)], RD: [pr(3, RD), pr(5, RD)]}) is None


def test_with_no_stall_webhook_swarmbot_is_woken_never_only_a_log_line(monkeypatch):
    woke = []
    note = stall.notify('stalled: #5', stall.key(5, 'h', 'x'), pr=5,
                        wake=lambda text, key, pr=None, kind=None, now=None: woke.append((text, key, pr, kind)))
    assert woke == [('stalled: #5', 'stall:#5@h:x', 5, 'stall')] and 'swarmbot woken' in note


def test_a_failed_swarmbot_wake_is_tried_again(monkeypatch):
    """Codex on PR #194: with no stall URL, the key is marked only after the swarmbot wake
    POST is delivered. No wake URL: the real wake_now fails, and the next pass sends again."""
    note = stall.notify('stalled: #5', 'k')
    assert 'the swarmbot wake POST failed' in note
    woke = []
    note = stall.notify('stalled: #5', 'k', wake=lambda text, key, **kw: woke.append(key) or True)
    assert woke == ['stall:k'] and 'swarmbot woken' in note
    assert stall.notify('stalled: #5', 'k') == 'notice already sent'


def test_wake_now_waits_for_the_answer(monkeypatch):
    from tangentswarm import webhook
    seen = []
    monkeypatch.setattr(webhook, 'post_wake', lambda payload, background=True, **kw: seen.append(background) or True)
    assert stall.wake_now('t', 'k', pr=5) is True and seen == [False]
    assert stall.wake_now('t', 'k', post=lambda payload: False) is False


def test_a_failed_post_is_tried_again(monkeypatch):
    stall.STALL_URL_FILE.write_text('https://example.invalid/stall\n')
    tries = []
    post = lambda payload, **k: tries.append(1) or False  # noqa: E731
    assert 'failed' in stall.notify('t', 'k', post=post)
    assert stall.notify('t', 'k', post=lambda payload, **k: True) == 'sent to the stall webhook'


def test_the_stall_key_ignores_changing_details():
    assert stall.key(9, 'a' * 40, 'it is being updated onto main; its tests run on b9-premerge (x)') == \
        stall.key(9, 'a' * 40, 'it is being updated onto main; its tests run on b9-premerge (y)')
    assert stall.key(9, 'a' * 40, 'it conflicts with main in x') != stall.key(9, 'b' * 40, 'it conflicts with main in x')


def test_the_cascade_names_the_blocked_top_pr_in_its_stall_notice(monkeypatch, tmp_path):
    """The whole pass: #580 conflicts with main, so the fill waits and the notice names it."""
    from test_advance import cascade
    sent = []
    monkeypatch.setattr(stall, 'notify', lambda text, k, pr=None: sent.append(text) or 'ok')
    c = {HR: [pr(1, HR)], RD: [pr(580, RD), pr(581, RD)]}
    out, pulled = cascade(monkeypatch, tmp_path, c, CascadeGate(), main_dirty={580})  # sets up the fakes
    assert pulled == []
    out = []
    cas = A.Cascade(g=CascadeGate(), dry_run=True, out=out.append, sleep=lambda s: None)
    cas.pulled = []
    cas.stall(cas.fill())
    assert any(l == ('STALL_NOTICE (would send): The flow into Staging is stalled: Staging has 0 of 2. '
                     '#580 (the top Ready PR) blocks it: it conflicts with main in f580.ts.') for l in out)


# -- Codex on PR #147: every pull path waits for Codex on a fix head ---------------------------------

def fix_record(n, head):
    with flow.fix_update() as recs:
        recs[str(n)] = dict(head=head, kind='conflict', relayed=head)


def clean_review(head):
    return {'nodes': [{'author': {'login': A.CODEX}, 'commit': {'oid': head}, 'comments': {'totalCount': 0}}]}


def test_the_step_pull_waits_for_codex_on_a_fix_head(monkeypatch):
    from test_flow import card as fcard, make_flow, premerged
    prs = {1: fcard(1, HR), 7: fcard(7, RD, rank=0), 9: fcard(9, RD)}
    fix_record(7, 'old' * 13 + 'o')
    f, g = make_flow(prs)
    reviews = {'nodes': []}
    g['fetch'] = lambda n, refresh=False: {'number': n, 'headRefOid': prs[7]['head'], 'reviews': reviews}
    premerged(monkeypatch, f, {7: 'v7', 9: 'v9'})
    started = []
    monkeypatch.setattr(f, 'start_pull', lambda p, s, tip=None, pre_merged=False, fm=None: started.append(p['number']))
    f.step()
    assert started == [] and any('#7 (the top Ready PR) its fixed head' in n and 'waits for Codex' in n for n in f.notes)
    reviews.update(clean_review(prs[7]['head']))
    f.step()
    assert started == [7]


def test_the_batch_pull_waits_for_codex_on_a_fix_head(world, monkeypatch):
    w, s, h, origin = world
    fix_record(9, 'old')
    f, _ = make(world)
    reviews = {'nodes': []}
    f.g['fetch'] = lambda n, refresh=False: {'number': n, 'headRefOid': h['z'], 'reviews': reviews}
    p9 = card(9, RD, h['z'])
    assert f.pull_batch({}, {RD: [p9]}, s, room=1) == []
    assert 'waits for Codex' in f.blocked[9] and remote(s, origin, 'b9-premerge') is None  # not even pre-merged
    reviews.update(clean_review(h['z']))
    f2, _ = make(world)
    f2.g['fetch'] = f.g['fetch']
    assert [p['number'] for p in f2.pull_batch({}, {RD: [p9]}, s, room=1)] == [9]
    assert flow.load_fixes()['9']['head'] == h['z']


def test_green_tests_on_an_unreviewed_head_keep_the_fix_record(world, ci):
    """Neighbor case: the tests pass on the -vN of a new head that Codex has not passed yet:
    the fix record (and so the Codex gate) stays."""
    w, s, h, origin = world
    fix_record(9, 'old')
    f, _ = make(world)
    ci['install'](f)
    ci['default'] = GREEN
    p9 = card(9, RD, h['z'])
    tip = f.premerge({RD: [p9]}, s)[9]
    f2, _ = make(world)
    ci['install'](f2)
    assert f2.tip_tests(p9, tip) is None and flow.fixing(9)


# -- tangentswarm #260: the stall notice reads the tip tests again right before it is sent ----------

TIP = 't' * 40


def tip_waiting(monkeypatch, runs, since, now=10_000):
    """Top Ready PR 580 waits for its tests on b580-v1 (the reason tip_tests gave earlier in
    the pass); the tip runs are now `runs`, and the tests started at `since`."""
    monkeypatch.setattr(flow, 'PREMERGE_TESTS', ('rs.yml',))
    posts = []
    stall.STALL_URL_FILE.write_text('https://example.invalid/stall\n')
    monkeypatch.setattr(W, 'post_wake', lambda payload, **k: posts.append(payload) or True)
    rec = dict(head='5' * 40, vbranch='b580-v1', tip=TIP, dispatched=TIP)
    if since is not None:
        rec['dispatched_at'] = since
    flow.set_premerge(580, rec)
    cols = {HR: [pr(1, HR)], RD: [pr(580, RD), pr(581, RD)]}
    c, out = stalled(monkeypatch, cols, {580: f'{flow.TIP_RUNNING} b580-v1 (CI is still running: "rs.yml")'})
    c.f.tip_wait[580] = ('b580-v1', TIP)
    c.f.g['tip_runs'] = lambda tip: runs if tip == TIP else pytest.fail(f'read of {tip}')
    c.f.now = lambda: now
    return c, cols, posts, out


def test_tests_that_pass_by_the_time_of_the_notice_are_no_stall(monkeypatch):
    """Class 1 (recheck right before the action): the pass read the tip tests as running; they
    are green when the notice would go out. The fresh read wins: no notice."""
    c, cols, posts, out = tip_waiting(monkeypatch, GREEN, since=9_000)
    assert c.stall(cols) is None and posts == []
    assert out[-1] == 'STALL_CHECK: #580: its tests on b580-v1 tttttttt pass now: no stall; the next pass moves it up'


def test_tests_that_just_started_are_a_wait_not_a_stall(monkeypatch):
    """Platform #813, 2026-12-07 12:33 PM ET: the tests on the -vN tip started 8 s before the
    notice. Tests that run for less than TIP_CI_GRACE are a wait: no notice."""
    c, cols, posts, out = tip_waiting(monkeypatch, RUNNING, since=10_000 - 8)
    assert c.stall(cols) is None and posts == []
    assert out[-1].startswith('STALL_CHECK: #580: its tests on b580-v1 tttttttt started 0 min ago and still run')


def test_tests_that_run_past_the_grace_are_a_stall_that_names_the_tip(monkeypatch):
    c, cols, posts, out = tip_waiting(monkeypatch, RUNNING, since=10_000 - A.TIP_CI_GRACE - 60)
    text = c.stall(cols)
    mins = (A.TIP_CI_GRACE + 60) // 60
    assert text.endswith(f'#580 (the top Ready PR) blocks it: it is being updated onto main; its tests on '
                         f'b580-v1 tttttttt (its update onto main, not the PR head) still run for {mins} min '
                         '(CI is still running: "rs.yml").')
    assert [p['text'] for p in posts] == [text]


def test_a_record_with_no_start_time_is_told_from_the_fresh_read(monkeypatch):
    """A record from before #260 has no dispatched_at: the notice goes out, from the fresh read."""
    c, cols, posts, out = tip_waiting(monkeypatch, RUNNING, since=None)
    assert 'not the PR head) still run (CI is still running: "rs.yml")' in c.stall(cols) and len(posts) == 1


def test_tests_that_failed_by_the_time_of_the_notice_say_so(monkeypatch):
    c, cols, posts, out = tip_waiting(monkeypatch, RED, since=9_000)
    assert c.stall(cols).endswith('blocks it: its tests fail after the update onto main (b580-v1 tttttttt): '
                                  '"rs.yml" failure on this head.')


def test_a_newer_pre_merge_is_not_this_wait(monkeypatch):
    """Class 1: another writer gave the PR a new tip after the pass read it: the fresh read of
    the old tip does not decide; the reason of the pass stands."""
    c, cols, posts, out = tip_waiting(monkeypatch, GREEN, since=9_000)
    flow.set_premerge(580, dict(head='5' * 40, vbranch='b580-v2', tip='u' * 40))
    assert 'its tests run on b580-v1' in c.stall(cols) and len(posts) == 1


def test_the_tip_test_start_is_recorded_and_the_wait_is_known(world, ci):
    """tip_tests records when the tests start (dispatched_at) and marks the PR as waiting for
    them (tip_wait); a green tip ends the wait."""
    w, s, h, origin = world
    f, _ = make(world)
    ci['install'](f)
    p9 = card(9, RD, h['z'])
    tip = f.premerge({HR: [card(1, HR, h['hr1'])], RD: [p9]}, s)[9]
    assert flow.load_premerge()['9']['dispatched_at'] == 10_000 and f.tip_wait[9] == ('b9-premerge', tip)
    assert f.tip_ci_now(9) == dict(vn='b9-premerge', tip=tip, since=10_000, why='CI is still running: "rs.yml"')
    ci['runs'][tip] = GREEN
    assert f.tip_ci_now(9)['why'] is None
    f._tested = {}
    assert f.tip_tests(p9, tip) is None and 9 not in f.tip_wait
