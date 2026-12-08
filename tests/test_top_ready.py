"""tangentswarm #146 (Michal 2026-11-18 2:09-2:18 PM ET): the fill deals only with the top Ready
PR, updates it onto main after every merge and runs its tests again, fixes it in place (never
In Progress), and tells Michal at once when the flow stalls. No network: GitHub, the workflow
runs, the workers and the webhooks are fakes; the git repos are local."""

import pytest

from tangentswarm import ghretry
from tangentswarm import advance as A, board, flow, stall, webhook as W

from test_advance import CascadeGate, pr
from test_premerge import card, run
from test_webhook import Fake, codex_pr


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


# -- Codex on PR #147: every pull path waits for Codex on a fix head ---------------------------------

# -- tangentswarm #260: the stall notice reads the tip tests again right before it is sent ----------
