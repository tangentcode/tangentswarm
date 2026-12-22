"""tangentswarm #200: a PR that sits in Auto Review too long is re-checked and reported."""
from tangentswarm import advance as A
from tangentswarm import autosit, board
from tangentswarm import watchdog as WD

H = 3600
T0 = 1_800_000_000  # 2027-01-15
HEAD = 'a' * 40
P6 = board.BOARDS[1]
SWARM = 'tangentcode/tangentswarm'


def iso(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def node(n, since, col=board.AUTO_REVIEW, repo='tangentcode/platform', head=HEAD, pushed=None, state='OPEN',
         kind='PullRequest', b=None):
    c = {'__typename': kind, 'number': n, 'title': f't{n}', 'state': state, 'isDraft': False,
         'url': f'https://github.com/{repo}/pull/{n}', 'repository': {'nameWithOwner': repo}, 'headRefOid': head,
         'commits': {'nodes': [{'commit': {'committedDate': iso(pushed if pushed is not None else since - H)}}]}}
    return {'id': f'I{n}', 'content': c,
            'fieldValueByName': {'name': col, 'optionId': (b or board.DEFAULT).option[col], 'updatedAt': iso(since)}}


class Gql:
    """A fake gql: {board number: [item nodes]}, two pages each; a board in fail raises."""
    def __init__(self, boards, fail=(), details=None):
        self.boards, self.fail, self.details = boards, set(fail), details or {}

    def __call__(self, q, org=None, n=None, c=None):
        if 'pullRequest(number:' in q:
            k = int(q.split('pullRequest(number:')[1].split(')')[0])
            if k not in self.details:
                raise RuntimeError('not found')
            return {'repository': {'p': self.details[k]}}
        if n in self.fail:
            raise RuntimeError('rate limited')
        nodes = self.boards.get(n, [])
        page, half = (0 if c is None else 1), len(nodes) // 2
        part = nodes[:half] if page == 0 else nodes[half:]
        return {'organization': {'projectV2': {'items': {
            'nodes': part, 'pageInfo': {'hasNextPage': page == 0, 'endCursor': 'p1' if page == 0 else None}}}}}


class Rig:
    def __init__(self, ok=True):
        self.ok, self.bodies, self.queued = ok, [], []

    def send(self, body, k, now):
        self.bodies.append(body)
        return self.ok, 'sent (test)'

    def queue(self, args):
        self.queued.append(list(args))
        return 'queued (test)'

    def run(self, gql, now, apply=True):
        return autosit.run(gql, now, apply=apply, send=self.send, queue=self.queue,
                           why=lambda p: f"why #{p['number']}", hours=4)


def test_a_stalled_auto_review_pr_is_re_checked_and_reported_once_in_one_combined_report():
    g = Gql({4: [node(646, T0), node(662, T0 + H), node(3, T0 + 3 * H), node(4, T0, col=board.READY)],
             6: [node(7, T0, repo=SWARM, b=P6)]})
    r = Rig()
    lines = r.run(g, T0 + 5 * H)
    # re-check: the MinBot step, queued for the daemon (platform: no --repo)
    assert r.queued == [['--minbot', '646'], ['--minbot', '7', '--repo', SWARM], ['--minbot', '662']]
    assert len(r.bodies) == 1
    body = r.bodies[0]
    assert body.startswith('3 pull request(s) sit in Auto Review longer than 4 h with no move or push (tangentswarm #200)')
    assert ('- tangentcode/platform#646 t646: in Auto Review for 5h with no move or push (head aaaaaaaa). '
            'why #646. https://github.com/tangentcode/platform/pull/646') in body
    assert 'tangentcode/tangentswarm#7 t7: in Auto Review for 5h' in body
    assert '#3 ' not in body and '#4 ' not in body  # under the threshold; not in Auto Review
    assert 'sent (test)' in lines
    r.run(g, T0 + 5 * H + 1800)
    assert len(r.bodies) == 1  # no repeats across runs
    assert len(r.queued) == 6  # but the re-check is queued again on each run while it sits


def test_a_push_is_movement_and_restarts_the_stay():
    r = Rig()
    r.run(Gql({4: [node(646, T0, pushed=T0 + 3 * H)]}), T0 + 5 * H)
    assert r.bodies == [] and r.queued == []  # in the column 5 h, but pushed 2 h ago
    r.run(Gql({4: [node(646, T0, pushed=T0 + 3 * H)]}), T0 + 7 * H)
    assert len(r.bodies) == 1 and 'in Auto Review for 4h' in r.bodies[0]


def test_a_push_of_old_commits_restarts_the_stay_too():
    """Codex on PR #223: the commit date of a delayed push or a force-push to an older commit
    is old. The run that first sees the new head starts the stay."""
    r = Rig()
    r.run(Gql({4: [node(646, T0, pushed=T0)]}), T0 + 2 * H)  # first sight of head a: nothing yet
    old_commits = Gql({4: [node(646, T0, head='b' * 40, pushed=T0 - 10 * H)]})
    r.run(old_commits, T0 + 5 * H)  # head b seen now: its stay starts at T0 + 5 h
    assert r.bodies == [] and r.queued == []
    r.run(old_commits, T0 + 8 * H)
    assert r.bodies == [] and r.queued == []
    r.run(old_commits, T0 + 9 * H)
    assert len(r.bodies) == 1 and 'in Auto Review for 4h' in r.bodies[0] and 'head bbbbbbbb' in r.bodies[0]


def test_the_head_is_remembered_after_a_failed_report_but_not_in_a_dry_run():
    r = Rig(ok=False)
    r.run(Gql({4: [node(646, T0)]}), T0 + 5 * H)
    newhead = Gql({4: [node(646, T0, head='b' * 40)]})
    r.run(newhead, T0 + 6 * H)  # the report of head a failed; head b is still remembered
    r.ok = True
    r.run(newhead, T0 + 9 * H)
    assert len(r.bodies) == 1  # only the failed report of head a; head b is 3 h old
    autosit.run(Gql({4: [node(646, T0, head='c' * 40)]}), T0 + 9 * H + 1, apply=False,
                send=r.send, queue=r.queue, why=lambda p: 'w', hours=4)
    assert 'c' * 12 not in autosit.state_path().read_text()  # a dry run saves nothing
    r.run(newhead, T0 + 10 * H)
    assert len(r.bodies) == 2 and 'head bbbbbbbb' in r.bodies[1]


def test_a_new_stay_is_reported_again_and_a_pr_that_left_is_forgotten():
    r = Rig()
    r.run(Gql({4: [node(646, T0)]}), T0 + 5 * H)
    pushed = Gql({4: [node(646, T0, head='b' * 40, pushed=T0 + 6 * H)]})
    r.run(pushed, T0 + 7 * H)  # a new push: a run sees head b, its stay starts now
    r.run(pushed, T0 + 11 * H)  # stalled again
    assert len(r.bodies) == 2 and 'head bbbbbbbb' in r.bodies[1]
    r.run(Gql({4: [node(646, T0 + 12 * H, col=board.READY)]}), T0 + 12 * H)
    assert autosit.state_path().exists() and '646' not in autosit.state_path().read_text()
    r.run(Gql({4: [node(646, T0 + 13 * H)]}), T0 + 18 * H)  # back in Auto Review, stalled again
    assert len(r.bodies) == 3


def test_a_dry_run_queues_nothing_sends_nothing_and_saves_nothing():
    r = Rig()
    lines = r.run(Gql({4: [node(646, T0)]}), T0 + 5 * H, apply=False)
    assert r.queued == [] and r.bodies == [] and not autosit.state_path().exists()
    assert lines[0] == 'tangentcode/platform#646: would queue swarm-advance --minbot 646'
    assert lines[-1] == 'dry run: not sent'


def test_a_failed_report_is_not_marked_and_the_next_run_tries_again():
    g = Gql({4: [node(646, T0)]})
    r = Rig(ok=False)
    r.run(g, T0 + 5 * H)
    r.ok = True
    r.run(g, T0 + 6 * H)
    r.run(g, T0 + 7 * H)
    assert len(r.bodies) == 2


def test_a_board_whose_read_fails_keeps_its_keys():
    cards = {4: [], 6: [node(7, T0, repo=SWARM, b=P6)]}
    r = Rig()
    r.run(Gql(cards), T0 + 5 * H)
    lines = r.run(Gql(cards, fail={6}), T0 + 6 * H)
    assert lines[0] == 'Project 6 not read: RuntimeError: rate limited'
    r.run(Gql(cards), T0 + 7 * H)
    assert len(r.bodies) == 1


def test_closed_prs_issues_other_repos_and_cards_without_a_status_time_are_skipped():
    n = node(5, T0)
    n['fieldValueByName'].pop('updatedAt')
    g = Gql({4: [node(1, T0, state='CLOSED'), n, node(2, T0, repo='someone/else'), node(8, T0, kind='Issue'),
                 {'id': 'D', 'fieldValueByName': None, 'content': {'__typename': 'DraftIssue'}}]})
    r = Rig()
    lines = r.run(g, T0 + 5 * H)
    assert r.bodies == [] and r.queued == [] and lines == ['0 PR(s) in Auto Review past 4 h, nothing new']


def test_the_threshold_is_one_config_value():
    from tangentswarm import config
    assert config.get('sitting', 'auto_review_hours') == 4 and autosit.HOURS == 4


# -- the reason: the MinBot check now ---------------------------------------------------

def receipt(head):
    return {'author': {'login': 'chatgpt-codex-connector[bot]'},
            'body': f"Codex Review: Didn't find any major issues. :+1:\n\n**Reviewed commit:** `{head[:10]}`"}


def details(head=HEAD, **kw):
    d = {'number': 646, 'isDraft': False, 'headRefOid': head, 'baseRefName': 'main', 'mergeable': 'MERGEABLE',
         'comments': {'nodes': [receipt(head)]}, 'reviews': {'nodes': []}, 'reviewThreads': {'nodes': []}}
    d.update(kw)
    return d


def pr(repo='tangentcode/platform'):
    return dict(board=4, repo=repo, number=646, title='t', url='u', head=HEAD, since=T0)


def test_the_reason_is_the_minbot_check_now_and_what_the_re_check_does():
    green = lambda h, repo: [{'name': 'Linux', 'status': 'completed', 'conclusion': 'success'}]
    running = lambda h, repo: [{'name': 'Linux', 'status': 'in_progress', 'conclusion': None}]
    # platform #646 and #662: a clean Codex review and green CI, yet nothing moved them
    # tangentswarm #411: under the Merging place a pass waits in Auto Review; it never says Ready
    why = autosit.reason(Gql({}, details={646: details()}), pr(), runs=green)
    assert why == ('MinBot check now: it passes; the PR stays in Auto Review and waits for its Merging turn, '
                   'unless an hr-gate row (1, 2, 3 or 5) fails')
    assert 'Ready' not in why
    thread = {'isResolved': False, 'isOutdated': False,
              'comments': {'nodes': [{'author': {'login': 'chatgpt-codex-connector[bot]'}, 'originalCommit': {'oid': HEAD}}]}}
    why = autosit.reason(Gql({}, details={646: details(reviewThreads={'nodes': [thread]})}), pr(), runs=green)
    assert why == 'MinBot check now: has 1 open Codex thread(s) on aaaaaaaa; the re-check sends it back to rework'
    why = autosit.reason(Gql({}, details={646: details(mergeable='CONFLICTING')}), pr(), runs=green)
    assert why.endswith('conflicts with main (GitHub mergeable); the re-check sends it back to rework')
    why = autosit.reason(Gql({}, details={646: details()}), pr(), runs=running)
    assert why.startswith('MinBot check now: ' + A.CI_RUNNING)
    why = autosit.reason(Gql({}, details={646: details(comments={'nodes': []})}), pr(), runs=green)
    assert why == 'MinBot check now: not Codex-clean on aaaaaaaa'
    assert autosit.reason(Gql({}), pr()) == 'MinBot check not read (RuntimeError: not found)'


def test_the_reason_on_a_board_without_staging_is_its_gate(monkeypatch):
    monkeypatch.setattr(A, 'check_runs', lambda h, repo=None: [])
    assert autosit.reason(Gql({}, details={646: details()}), pr(SWARM)) == (
        'MinBot check now: it passes; the re-check moves it to Ready '
        '(to Human Review when it has the human-review label)')
    why = autosit.reason(Gql({}, details={646: details(mergeable='UNKNOWN')}), pr(SWARM))
    assert why == 'MinBot check now: GitHub has not confirmed it merges cleanly yet (mergeable UNKNOWN)'


def test_the_default_reason_reads_the_pr_and_goes_in_the_report(monkeypatch):
    monkeypatch.setattr(A, 'check_runs', lambda h, repo=None: [])
    r = Rig()
    autosit.run(Gql({4: [node(646, T0)]}, details={646: details()}), T0 + 5 * H, apply=True,
                send=r.send, queue=r.queue, hours=4)
    assert 'MinBot check now: it passes; the PR stays in Auto Review and waits for its Merging turn' in r.bodies[0]
    assert 'moves it to Ready' not in r.bodies[0]  # tangentswarm #411: a platform pass waits for the place


# -- delivery and the watchdog ----------------------------------------------------------

def test_the_report_goes_to_the_stall_webhook_with_its_own_kind(monkeypatch):
    from tangentswarm import sitting, stall, webhook
    posted = []
    monkeypatch.setattr(webhook, 'post_wake', lambda payload, url_file=None, key_file=None, background=True:
                        posted.append((url_file, payload)) or True)
    stall.STALL_URL_FILE.parent.mkdir(parents=True, exist_ok=True)
    stall.STALL_URL_FILE.write_text('https://example.test/stall\n')
    r = Rig()
    autosit.run(Gql({4: [node(646, T0)]}), T0 + 5 * H, apply=True, queue=r.queue, why=lambda p: 'w', hours=4)
    assert posted[0][0] == stall.STALL_URL_FILE and posted[0][1]['kind'] == 'auto-review-sitting'
    assert sitting.deliver('x', 'k', T0)[0] is True and posted[1][1]['kind'] == 'sitting'  # #182 unchanged


def test_with_no_url_the_report_wakes_swarmbot_and_is_marked_only_when_delivered(monkeypatch):
    from tangentswarm import webhook
    answers = iter([False, True])
    seen = []
    monkeypatch.setattr(webhook, 'post_wake', lambda payload, **k: seen.append(payload) or next(answers))
    r = Rig()
    g = Gql({4: [node(646, T0)]})
    lines = autosit.run(g, T0 + 5 * H, apply=True, queue=r.queue, why=lambda p: 'w', hours=4)
    import json
    assert 'the swarmbot wake POST failed' in lines[-1]
    assert json.loads(autosit.state_path().read_text())['reported'] == {}  # not marked
    lines = autosit.run(g, T0 + 6 * H, apply=True, queue=r.queue, why=lambda p: 'w', hours=4)
    assert 'swarmbot woken' in lines[-1] and seen[-1]['key'].startswith('auto-review-sitting:')


def test_the_re_check_is_the_swarm_advance_queue(monkeypatch):
    seen = []
    monkeypatch.setattr(A, 'queue_self', lambda args=(), qdir=None: seen.append(list(args)) or 'queued')
    assert autosit.queue_recheck(['--minbot', '646']) == 'queued' and seen == [['--minbot', '646']]
    assert autosit.recheck_args(pr()) == ['--minbot', '646']
    assert autosit.recheck_args(pr(SWARM)) == ['--minbot', '646', '--repo', SWARM]


def test_the_watchdog_runs_it_at_startup_and_then_every_half_hour():
    calls = []
    w = WD.Watchdog(g={'gql': None}, autosit=lambda now: calls.append(now) or ['x'], out=lambda line: None,
                    panes=object())
    assert w.autosit_tick(T0) == ['x']
    assert w.autosit_tick(T0 + autosit.EVERY - 1) == []
    assert w.autosit_tick(T0 + autosit.EVERY) == ['x']
    assert calls == [T0, T0 + autosit.EVERY]
    import testknobs  # Codex on PR #571: the period is a knob; the default holds only when no knob sets it
    assert autosit.EVERY == int(testknobs.ACTIVE.get('SWARM_AUTOSIT_EVERY', 1800))


def test_a_pr_that_waits_for_the_staging_place_is_not_stuck(monkeypatch):
    """tangentswarm #211: a PR that passed its MinBot check on its head waits in Auto Review for
    the Merging place. The timer logs it as waiting: no re-check, no report."""
    from tangentswarm import stagingplace
    stagingplace.note_waiting(646, HEAD)
    g = Gql({4: [node(646, T0), node(662, T0)]})
    r = Rig()
    lines = r.run(g, T0 + 5 * H)
    assert r.queued == [['--minbot', '662']]
    assert '#646' not in r.bodies[0] and '#662' in r.bodies[0]
    assert any(l.startswith('tangentcode/platform#646: waits for the Merging place') for l in lines)
    stagingplace.save({'current': None, 'waiting': {}})  # it no longer waits: the same PR is a stall
    r = Rig()
    r.run(Gql({4: [node(646, T0)]}), T0 + 50 * H)
    assert r.queued == [['--minbot', '646']]
