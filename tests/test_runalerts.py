"""tangentswarm #322: a failed workflow run is alerted once, never re-reported. No network."""
import json
import threading

from tangentswarm import board
from tangentswarm import runalerts as RA
from tangentswarm import webhook as W

REPO = 'tangentcode/tangentswarm'
DEPLOY = '.github/workflows/deploy-swarm-tmux.yml'
TESTS = '.github/workflows/tests.yml'


def run(rid, conclusion='failure', at='2026-12-07T16:49:00Z', wf=7, path=DEPLOY, branch='main',
        name='Deploy swarm-tmux'):
    return {'id': rid, 'workflow_id': wf, 'path': path, 'name': name, 'head_branch': branch,
            'head_sha': 'a' * 40, 'status': 'completed', 'conclusion': conclusion, 'created_at': at,
            'html_url': f'https://github.com/{REPO}/actions/runs/{rid}'}


LIVE = {'paths': {DEPLOY, TESTS}, 'deleted': set()}
GONE = {'paths': {TESTS}, 'deleted': set()}  # #269 removed the deploy workflow file


def sender(ok=True):
    sent = []

    def send(text, key):
        sent.append((text, key))
        return ok, 'sent (test)'
    return sent, send


def test_the_same_failed_run_seen_twice_is_alerted_once():
    """Class 5: a duplicate delivery, or a second pass over the same history, is no new alert."""
    sent, send = sender()
    first = RA.check(REPO, runs=[run(1)], live=LIVE, send=send)
    assert [w['id'] for w in first['new']] == [1] and first['sent']
    again = RA.check(REPO, runs=[run(1)], live=LIVE, send=send)
    assert again['new'] == [] and again['gone'] == [] and again['suppressed'] == 1
    assert len(sent) == 1 and 'Deploy swarm-tmux' in sent[0][0] and 'runs/1' in sent[0][0]


def test_a_new_failure_is_alerted_right_away():
    """The dedupe never delays: a new run id on the same workflow is alerted on the pass that sees it."""
    sent, send = sender()
    RA.check(REPO, runs=[run(1)], live=LIVE, send=send)
    res = RA.check(REPO, runs=[run(1), run(2, at='2026-12-07T17:00:00Z')], live=LIVE, send=send)
    assert [w['id'] for w in res['new']] == [2] and res['sent']
    assert len(sent) == 2 and 'runs/2' in sent[1][0] and 'runs/1' not in sent[1][0]


def test_a_deleted_workflows_old_runs_are_reported_once_and_never_again():
    """The incident: five failed runs of a removed workflow, still the newest in the run list."""
    sent, send = sender()
    old = [run(i, at=f'2026-12-07T16:{40 + i}:00Z') for i in range(1, 6)]
    res = RA.check(REPO, runs=old, live=GONE, send=send)
    assert res['new'] == [] and len(res['gone']) == 5
    assert len(sent) == 1 and 'the workflow is gone' in sent[0][0] and '5 failed run(s)' in sent[0][0]
    for _ in range(3):  # every later pass (the hook, the sweep, a bot check) reads the same history
        later = RA.check(REPO, runs=old, live=GONE, send=send)
        assert later['new'] == [] and later['gone'] == [] and later['suppressed'] == 5
    assert len(sent) == 1


def test_a_workflow_deleted_in_the_api_is_gone_too():
    sent, send = sender()
    res = RA.check(REPO, runs=[run(9)], live={'paths': {DEPLOY}, 'deleted': {'7'}}, send=send)
    assert [w['id'] for w in res['gone']] == [9] and 'gone' in sent[0][0]


def test_an_unknown_workflow_list_never_hides_a_new_failure():
    """A failed read of the workflows (live None) counts no run as gone: the failure is new."""
    sent, send = sender()
    res = RA.check(REPO, runs=[run(1)], read_live_too=False, send=send)
    assert [w['id'] for w in res['new']] == [1] and len(sent) == 1


def test_a_later_success_on_the_same_branch_resolves_the_failure():
    sent, send = sender()
    RA.check(REPO, runs=[run(1)], live=LIVE, send=send)
    assert [k for k, _ in RA.open_failures(REPO)] == [f'{REPO}#1']
    ok = run(2, 'success', at='2026-12-07T17:00:00Z')
    res = RA.check(REPO, runs=[ok], live=LIVE, send=send)  # the success event comes alone
    assert RA.open_failures(REPO) == [] and res['new'] == [] and len(sent) == 1


def test_a_success_on_another_branch_or_workflow_does_not_resolve():
    sent, send = sender()
    RA.check(REPO, runs=[run(1)], live=LIVE, send=send)
    RA.check(REPO, runs=[run(2, 'success', at='2026-12-07T17:00:00Z', branch='other'),
                         run(3, 'success', at='2026-12-07T17:00:00Z', wf=8, path=TESTS, name='tests')],
             live=LIVE, send=send)
    assert [k for k, _ in RA.open_failures(REPO)] == [f'{REPO}#1']


def test_a_failure_older_than_a_success_is_not_alerted():
    """Class 5: a late event of an old failure, after a newer success of its workflow and branch."""
    sent, send = sender()
    RA.check(REPO, runs=[run(2, 'success', at='2026-12-07T17:00:00Z')], live=LIVE, send=send)
    res = RA.check(REPO, runs=[run(1, at='2026-12-07T16:49:00Z')], live=LIVE, send=send)
    assert res['new'] == [] and sent == []
    hist = RA.check(REPO, runs=[run(3, at='2026-12-07T16:00:00Z'), run(4, 'success', at='2026-12-07T16:10:00Z')],
                    live=LIVE, send=send)
    assert hist['new'] == [] and sent == []


def test_a_failed_send_is_not_recorded_and_is_tried_again():
    """Class 3: record the outcome, not the attempt."""
    sent, send = sender(ok=False)
    res = RA.check(REPO, runs=[run(1)], live=LIVE, send=send)
    assert not res['sent'] and 'next pass tries again' in res['note']
    assert f'{REPO}#1' not in RA.load()['runs']
    sent2, send2 = sender()
    assert [w['id'] for w in RA.check(REPO, runs=[run(1)], live=LIVE, send=send2)['new']] == [1]
    assert len(sent2) == 1


def test_the_same_run_id_in_two_repos_does_not_collide():
    """Class 4: run ids are keyed by repo."""
    sent, send = sender()
    RA.check(REPO, runs=[run(1)], live=LIVE, send=send)
    other = RA.check('tangentcode/methodology', runs=[run(1)], live=LIVE, send=send)
    assert [w['id'] for w in other['new']] == [1] and len(sent) == 2


def test_two_checks_at_once_alert_once(tmp_path):
    """Classes 2 and 5: two processes see the same failure at once; the lock lets one alert."""
    sent = []
    gate = threading.Event()

    def slow_send(text, key):
        gate.wait(0.2)
        sent.append(key)
        return True, 'sent (test)'
    ts = [threading.Thread(target=RA.check, args=(REPO,), kwargs=dict(runs=[run(1)], live=LIVE, send=slow_send))
          for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(sent) == 1


def test_a_dry_check_sends_and_records_nothing():
    sent, send = sender()
    res = RA.check(REPO, runs=[run(1)], live=LIVE, send=send, dry=True)
    assert [w['id'] for w in res['new']] == [1] and sent == [] and RA.load()['runs'] == {}


def test_reads_use_one_page_of_runs_and_the_default_branch_files():
    pages = {f'repos/{REPO}/actions/runs?status=completed&per_page=100': {'workflow_runs': [run(1)]},
             f'repos/{REPO}/actions/workflows?per_page=100': {'workflows': [
                 {'id': 7, 'path': DEPLOY, 'state': 'active'}, {'id': 8, 'path': TESTS, 'state': 'active'}]},
             f'repos/{REPO}/contents/.github/workflows': [{'path': TESTS}]}
    sent, send = sender()
    res = RA.check(REPO, sh=lambda p: pages[p], send=send)
    assert [w['id'] for w in res['gone']] == [1]  # still "active" in the API, but the file is gone


def test_a_missing_workflows_folder_means_every_file_is_gone():
    def sh(p):
        if 'contents' in p:
            raise RuntimeError('gh: Not Found (HTTP 404)')
        return {'workflows': []}
    assert RA.read_live(REPO, sh=sh) == {'paths': set(), 'deleted': set()}


def test_the_record_is_written_atomically_and_keeps_other_keys():
    sent, send = sender()
    RA.check(REPO, runs=[run(1)], live=LIVE, send=send)
    data = json.loads(RA.RECORD.read_text())
    assert f'{REPO}#1' in data['runs'] and data['runs'][f'{REPO}#1']['alerted_at']
    assert not list(RA.RECORD.parent.glob('run-alerts.json.*.tmp'))


def test_the_cli_check_exits_1_only_for_new_alerts(monkeypatch, capsys):
    monkeypatch.setattr(RA, 'read_runs', lambda repo, sh=None: [run(1)])
    monkeypatch.setattr(RA, 'read_live', lambda repo, sh=None: LIVE)
    monkeypatch.setattr(RA, 'send_notice', lambda text, key: (True, 'sent (test)'))
    assert RA.main(['check', REPO]) == 1
    assert RA.main(['check', REPO]) == 0
    assert 'already alerted' in capsys.readouterr().out
    assert RA.main(['status', REPO]) == 0
    assert f'{REPO}#1' in capsys.readouterr().out


# -- the webhook path -----------------------------------------------------------------------------

def wf_event(o, action='completed', repo=REPO):
    return {'action': action, 'repository': {'full_name': repo}, 'workflow_run': dict(o, pull_requests=[])}


def test_the_webhook_routes_a_no_pr_run_of_a_flow_repo_to_the_run_check():
    assert board.is_flow_repo(REPO)
    acts = W.classify('workflow_run', wf_event(run(1)))
    assert [a.kind for a in acts] == ['run_alert'] and acts[0].args['run']['id'] == 1
    assert [a.kind for a in W.classify('workflow_run', wf_event(run(1), action='requested'))] == ['skip']


def test_the_webhook_alerts_a_duplicate_delivery_once():
    """Class 5: the same workflow_run event delivered twice is one alert."""
    sent, send = sender()
    ex = W.Executor(g={}, dry=False)
    ex.run_check = lambda repo, runs, read_live_too: RA.check(repo, runs=runs, read_live_too=read_live_too,
                                                              send=send)
    for _ in range(2):
        ex.run(W.classify('workflow_run', wf_event(run(1)))[0])
    assert len(sent) == 1


# -- the watchdog path ----------------------------------------------------------------------------

def test_the_watchdog_runs_the_check_every_runs_every_and_not_on_a_dry_run():
    from tangentswarm import watchdog as WD
    calls = []
    w = WD.Watchdog(g={'gql': None}, runs=lambda: calls.append(1) or ['runs: x'], out=lambda line: None)
    assert w.runs_pass() == ['runs: x'] and calls == [1]
    dry = WD.Watchdog(g={'gql': None}, runs=lambda: calls.append(1) or ['x'], out=lambda line: None, dry=True)
    assert dry.runs_pass() == [] and calls == [1]


def test_the_sweep_checks_each_flow_repo_and_one_failure_never_stops_the_others(monkeypatch):
    seen = []

    def check(repo, sh=None):
        seen.append(repo)
        if repo == 'a/broken':
            raise RuntimeError('read failed')
        return {'new': [], 'gone': [], 'resolved': [], 'suppressed': 0, 'note': ''}
    monkeypatch.setattr(RA, 'check', check)
    lines = RA.sweep(repos=['a/broken', REPO])
    assert seen == ['a/broken', REPO] and 'read failed' in lines[0] and 'no failed run to alert' in lines[1]


# -- Codex on PR #339 -----------------------------------------------------------------------------

def test_the_sweep_read_leaves_out_the_runs_of_a_pr():
    """A PR's CI failure stays with the ci handler (the worker relay), not the run alert."""
    pr_run = dict(run(1, branch='feature'), pull_requests=[{'number': 5}])
    page = {'workflow_runs': [pr_run, dict(run(2), pull_requests=[])]}
    assert [w['id'] for w in RA.read_runs(REPO, sh=lambda p: page)] == [2]
    sent, send = sender()
    res = RA.check(REPO, sh=lambda p: page if 'runs' in p else {'workflows': []} if 'workflows?' in p
                   else [{'path': DEPLOY}], send=send)
    assert [w['id'] for w in res['new']] == [2] and 'runs/1' not in sent[0][0]


def test_a_successful_rerun_resolves_the_alerted_failure():
    """A re-run keeps the run id and created_at; its higher run_attempt makes it later."""
    sent, send = sender()
    RA.check(REPO, runs=[dict(run(1), run_attempt=1)], live=LIVE, send=send)
    RA.check(REPO, runs=[dict(run(1, 'success'), run_attempt=2)], live=LIVE, send=send)
    assert RA.open_failures(REPO) == [] and len(sent) == 1


def test_a_late_failed_attempt_after_a_successful_rerun_is_not_alerted():
    """Class 5: the attempt-1 failure event comes after the attempt-2 success of the same run."""
    sent, send = sender()
    RA.check(REPO, runs=[dict(run(1, 'success'), run_attempt=2)], live=LIVE, send=send)
    res = RA.check(REPO, runs=[dict(run(1), run_attempt=1)], live=LIVE, send=send)
    assert res['new'] == [] and sent == []


def test_a_success_in_the_same_second_as_a_later_failure_does_not_resolve_it():
    """The run id breaks a created_at tie: an older run's success never hides a newer failure."""
    sent, send = sender()
    res = RA.check(REPO, runs=[run(1, 'success'), run(2)], live=LIVE, send=send)
    assert [w['id'] for w in res['new']] == [2]


def test_an_older_record_with_bare_success_times_still_works():
    RA.save({'runs': {}, 'ok': {f'{REPO}|7|main': '2026-12-07T17:00:00Z'}})
    sent, send = sender()
    assert RA.check(REPO, runs=[run(1, at='2026-12-07T16:00:00Z')], live=LIVE, send=send)['new'] == []
    assert [w['id'] for w in RA.check(REPO, runs=[run(2, at='2026-12-07T18:00:00Z')], live=LIVE,
                                      send=send)['new']] == [2]
