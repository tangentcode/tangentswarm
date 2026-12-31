"""tangentswarm #136: refill Human Review and Staging within seconds of ANY event that frees a
Human Review slot (a merge, a close, a reject, any other move out), with no board re-read and
no re-checks of a Ready PR.

1. The webhook wakes swarm-promoted first for every such event (not only a merge).
2. An event that touches only what the movers do not read makes the board cache stale, not
   dirty: the movers use it at once; the other readers read the board as before. Issue and PR
   labels and milestones are followed from the event.
3. (gone with the old fill, tangentswarm #381: the Merging place moves the cards.)
4. A push to work starts the ptw staging deploy at once; a deploy end queues the cascade at
   once and starts the deploy again when work moved past what it built.
"""
import subprocess

import boardfake
import pytest

from tangentswarm import board, boardcache as B, flow, prbody, promoted as P, stagingdeploy, webhook as W

HR, ST, RD, IP, BL = board.HUMAN_REVIEW, board.STAGING, board.READY, board.IN_PROGRESS, board.BACKLOG


def node(n, col, kind='PullRequest', closes=()):
    c = {'__typename': kind, 'number': n, 'state': 'OPEN', 'headRefOid': f'{n:040d}', 'isDraft': False,
         'repository': {'nameWithOwner': B.REPO}, 'labels': {'nodes': []}}
    if closes:
        c['closingIssuesReferences'] = {'nodes': [{'number': i, 'repository': {'nameWithOwner': B.REPO},
                                                   'labels': {'nodes': []}} for i in closes]}
    return {'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': board.OPTION[col]}, 'content': c}


def counting(nodes):
    calls = []
    return boardfake.gql(nodes, calls), calls


def issue_event(action, n, **issue):
    return {'action': action, 'repository': {'full_name': B.REPO}, 'issue': dict(number=n, **issue)}


def item_event(item, col, frm=None, action='edited'):
    ch = {'field_node_id': board.DEFAULT.status_field, 'to': {'id': board.OPTION[col], 'name': col}}
    if frm:
        ch['from'] = {'id': board.OPTION[frm], 'name': frm}
    return {'action': action, 'projects_v2_item': {'node_id': item, 'project_node_id': board.DEFAULT.id},
            'changes': {'field_value': ch}}


# -- 2. the board cache: stale is not dirty -----------------------------------------------------

@pytest.mark.parametrize('event,payload', [
    ('issues', issue_event('opened', 30)),                       # a new issue (#569 on 2026-11-17)
    ('projects_v2_item', {'action': 'created',
                          'projects_v2_item': {'node_id': 'I30', 'project_node_id': board.DEFAULT.id}}),
    ('projects_v2_item', item_event('I30', BL)),                 # its first Status: Backlog
    ('projects_v2_item', item_event('I30', board.ACTIVE, frm=BL)),
    ('pull_request', {'action': 'opened', 'repository': {'full_name': B.REPO}, 'pull_request': {'number': 31}}),
    ('pull_request', {'action': 'edited', 'repository': {'full_name': B.REPO}, 'changes': {'body': {}},
                      'pull_request': {'number': 5, 'body': 'Fixes #40'}}),
    ('issues', issue_event('labeled', 30, labels=[{'name': 'fast-track'}])),  # an issue not in the cache
])
def test_an_event_only_other_readers_need_leaves_the_movers_on_the_cache(event, payload):
    gql, calls = counting([node(5, ST), node(6, HR)])
    B.snapshot(gql)
    B.apply_event(event, payload)
    assert len(calls) == 1
    P.read_columns(gql)                                    # a mover: the cache as is
    B.snapshot(gql, stale_ok=True)
    assert len(calls) == 1
    B.snapshot(gql)                                        # any other reader: the board again
    assert len(calls) == 2
    B.snapshot(gql)
    assert len(calls) == 2                                 # the read cleared the stale mark


@pytest.mark.parametrize('payload', [
    item_event('I30', ST),                                 # a card the cache does not hold, into Staging
    item_event('I30', IP, frm=RD),                         # out of Ready
    item_event('I5', HR, frm=RD),                          # a known card from the wrong column
    {'action': 'restored', 'projects_v2_item': {'node_id': 'I30', 'project_node_id': board.DEFAULT.id}},
])
def test_a_move_the_cache_cannot_follow_in_the_flight_columns_still_reads_the_board(payload):
    gql, calls = counting([node(5, ST), node(6, HR)])
    B.snapshot(gql)
    B.apply_event('projects_v2_item', payload)
    B.snapshot(gql, stale_ok=True)
    assert len(calls) == 2


def test_a_reopened_pr_still_reads_the_board_for_every_reader():
    gql, calls = counting([node(5, ST)])
    B.snapshot(gql)
    B.apply_event('pull_request', {'action': 'reopened', 'repository': {'full_name': B.REPO},
                                   'pull_request': {'number': 9}})
    B.snapshot(gql, stale_ok=True)
    assert len(calls) == 2


def test_an_older_issue_event_never_rolls_back_a_newer_label_or_milestone():
    """Codex on PR #138: per-field freshness for issue patches, on the issue node and on each
    PR's node of it. unlabeled (newer) then labeled (older): fast-track stays removed."""
    gql, calls = counting([node(5, ST, closes=[40]), node(40, BL, kind='Issue')])
    B.snapshot(gql)
    B.apply_event('issues', issue_event('labeled', 40, labels=[{'name': 'fast-track'}], updated_at='2026-11-17T17:00:05Z'))
    B.apply_event('issues', issue_event('unlabeled', 40, labels=[], updated_at='2026-11-17T17:00:09Z'))
    B.apply_event('issues', issue_event('labeled', 40, labels=[{'name': 'fast-track'}], updated_at='2026-11-17T17:00:07Z'))
    B.apply_event('issues', issue_event('milestoned', 40, milestone={'title': 'MVP'}, updated_at='2026-11-17T17:00:09Z'))
    B.apply_event('issues', issue_event('demilestoned', 40, milestone=None, updated_at='2026-11-17T17:00:01Z'))
    snap = B.snapshot(gql)
    assert len(calls) == 1
    c5 = next(c for _, c in B.open_prs(snap) if c['number'] == 5)
    issue = next(c for _, c in B.open_issues(snap) if c['number'] == 40)
    assert B.pr_labels(c5) == [] and B._names(issue) == []
    assert issue['milestone']['title'] == 'MVP' and B.closes(c5)[0]['milestone']['title'] == 'MVP'


def test_an_issue_event_older_than_the_board_read_is_skipped():
    old = node(40, BL, kind='Issue')
    old['content']['updatedAt'] = '2026-11-17T17:00:10Z'
    old['content']['labels'] = {'nodes': [{'name': 'fast-track'}]}
    gql, calls = counting([old])
    B.snapshot(gql)
    B.apply_event('issues', issue_event('unlabeled', 40, labels=[], updated_at='2026-11-17T17:00:02Z'))
    issue = next(c for _, c in B.open_issues(B.snapshot(gql)) if c['number'] == 40)
    assert B._names(issue) == ['fast-track'] and len(calls) == 1


def test_an_issue_event_with_no_time_is_not_applied_and_marks_the_cache_stale():
    gql, calls = counting([node(5, ST, closes=[40]), node(40, BL, kind='Issue')])
    B.snapshot(gql)
    B.apply_event('issues', issue_event('labeled', 40, labels=[{'name': 'fast-track'}]))
    assert B.pr_labels(next(c for _, c in B.open_prs(B.snapshot(gql, stale_ok=True)))) == []
    assert len(calls) == 1
    B.snapshot(gql)
    assert len(calls) == 2


def test_issue_labels_and_milestones_are_followed_into_the_prs_that_close_it():
    """The fast-track label of #568 on 2026-11-17 made the cache dirty; now the event patches
    the issue and every PR that closes it (the pick order), with no board read."""
    gql, calls = counting([node(5, ST, closes=[40]), node(40, BL, kind='Issue')])
    B.snapshot(gql)
    B.apply_event('issues', issue_event('labeled', 40, labels=[{'name': 'bug'}, {'name': 'fast-track'}],
                                        updated_at='2026-11-17T17:00:01Z'))
    B.apply_event('issues', issue_event('milestoned', 40, milestone={'title': 'MVP', 'due_on': '2026-12-01T08:00:00Z'},
                                        updated_at='2026-11-17T17:00:02Z'))
    snap = B.snapshot(gql)
    assert len(calls) == 1
    c5 = next(c for _, c in B.open_prs(snap) if c['number'] == 5)
    assert 'fast-track' in B.pr_labels(c5)
    assert B.pr_due(c5) == ('2026-12-01', 'MVP') or B.pr_due(c5)[1] == 'MVP'
    issue = next(c for _, c in B.open_issues(snap) if c['number'] == 40)
    assert B._names(issue) == ['bug', 'fast-track'] and issue['milestone']['title'] == 'MVP'
    B.apply_event('issues', issue_event('demilestoned', 40, milestone=None, updated_at='2026-11-17T17:00:03Z'))
    snap = B.snapshot(gql)
    assert len(calls) == 1 and next(c for _, c in B.open_issues(snap) if c['number'] == 40)['milestone'] is None


def test_a_pr_milestone_is_followed():
    gql, calls = counting([node(5, ST)])
    B.snapshot(gql)
    B.apply_event('pull_request', {'action': 'milestoned', 'repository': {'full_name': B.REPO},
                                   'pull_request': {'number': 5, 'milestone': {'title': 'ptw 15', 'due_on': None}}})
    snap = B.snapshot(gql)
    assert len(calls) == 1 and B.milestones(next(c for _, c in B.open_prs(snap))) == ['ptw 15']


def test_a_stale_mark_during_a_board_read_is_kept_after_it(tmp_path):
    """The event came after the read started: the read may not have it, so the stale mark stays
    (as a dirty mark does)."""
    t = [1000.0]
    gql0, _ = counting([node(5, ST)])
    B.snapshot(gql0, now=lambda: t[0])

    def gql(q, **v):
        B.patch({'op': 'stale'}, now=lambda: t[0] + 1)  # an event while the board is read
        return boardfake.answer([node(5, ST)])
    t[0] = 1000.0 + B.MAX_AGE + 5  # the sync is due
    B.snapshot(gql, now=lambda: t[0])
    raw = B._load(B.PATH)
    assert raw.get('stale') and not raw.get('dirty')


def test_a_stale_event_during_the_first_read_marks_it_stale_not_dirty():
    def gql(q, **v):
        B.apply_event('issues', issue_event('opened', 30))
        return boardfake.answer([node(5, ST)])
    B.snapshot(gql)
    raw = B._load(B.PATH)
    assert raw.get('stale') and not raw.get('dirty')


class Lock:
    def __init__(self, order):
        self.order = order

    def __enter__(self):
        self.order.append('lock')
        return self

    def __exit__(self, *a):
        self.order.append('unlock')
        return False


def test_the_resync_runs_after_the_refill_drain_and_outside_the_lock(monkeypatch):
    """Codex on PR #138: a stale cache was read again in side_work, before the drain of the
    queued refill cascade and under the serial lock: one board read before Ready -> Staging.
    Now the read runs last, after the drain and the unlock."""
    order = []
    cols = {HR: [{'number': 1}], ST: [{'number': 5}]}
    monkeypatch.setattr(P, 'read_columns', lambda gql, **k: cols)
    monkeypatch.setattr(P.gatelock, 'gate_lock', lambda name: Lock(order))
    monkeypatch.setattr(P.gatelock, 'queued', lambda **k: [])
    p = P.Promoter(g={'gql': None})
    p.last_main = 'o' * 40
    monkeypatch.setattr(p, 'clock_line', lambda: order.append('clock'))
    monkeypatch.setattr(p, 'side_work', lambda c: order.append('side') or ('m' * 40, True, []))
    monkeypatch.setattr(p, 'drain', lambda: order.append('drain') or [])
    monkeypatch.setattr(p, 'main_pass', lambda c, moved, main: order.append('main'))
    monkeypatch.setattr(p, 'prestaging_kick', lambda main: order.append('kick'))
    monkeypatch.setattr(p, 'resync', lambda: order.append('resync'))
    assert p.once() == 'promoted'  # tangentswarm #381: no card move here; main moved is the reason
    assert order == ['side', 'lock', 'clock', 'drain', 'main', 'kick', 'unlock', 'resync']


def test_an_idle_check_resyncs_and_a_dry_run_never_does(monkeypatch):
    order = []
    monkeypatch.setattr(P, 'read_columns', lambda gql, **k: {HR: [{'number': 1}, {'number': 2}]})
    monkeypatch.setattr(P.gatelock, 'queued', lambda **k: [])
    for dry, want in ((False, ['side', 'resync']), (True, ['side'])):
        order.clear()
        p = P.Promoter(g={'gql': None}, dry_run=dry)
        monkeypatch.setattr(p, 'side_work', lambda c: order.append('side') or (None, False, []))
        monkeypatch.setattr(p, 'resync', lambda: order.append('resync'))
        assert p.once() == 'idle' and order == want


def test_the_daemon_resyncs_a_stale_cache_after_the_move(tmp_path):
    gql, calls = counting([node(5, ST)])
    B.snapshot(gql)
    B.apply_event('issues', issue_event('opened', 30))
    p = P.Promoter(g={'gql': gql})
    p.resync()
    assert len(calls) == 2


# -- 1. the webhook wakes swarm-promoted for every freed Human Review slot ---------------------

def michal_move(frm, to):
    return {'action': 'edited', 'sender': {'login': W.MICHAL},
            'projects_v2_item': {'content_node_id': 'PR_x', 'node_id': 'IX', 'project_node_id': board.PROJECT_ID},
            'changes': {'field_value': {'field_node_id': board.STATUS_FIELD, 'from': {'id': board.OPTION[frm]},
                                        'to': {'id': board.OPTION[to]}}}}


class Ex(W.Executor):
    def __init__(self, col=HR, order=None):
        self.order = order if order is not None else []
        super().__init__(g={'project_id': lambda: 'P', 'STATUS_FIELD': 'F', 'gql': lambda q, **v: {}},
                         sh=lambda argv: self.order.append(('sh', argv[:3])) or '',
                         cascade=lambda: self.order.append('cascade') or 'queued',
                         give=lambda n, text: self.order.append(('relay', n)) or (True, 'sent'),
                         wake_post=lambda payload: None,
                         signal_promoted=lambda: self.order.append('signal') or 'woken (test)')
        self.col = col

    def card(self, n):
        return ('ITEM', self.col)

    def pr_of(self, node):
        self.order.append('pr_of')
        return 528

    def comments_since_head(self, n, before=None, anyone=False, answers=False, revisions=False):
        self.order.append(('comments', before, anyone))
        return list(getattr(self, 'said', []))


def test_a_reject_wakes_swarm_promoted_before_the_slow_relay():
    """platform #528 on 2026-11-17: the reject queued the cascade, but nothing woke the daemon:
    about 13 s until its next poll. Now the wake and the cascade go first."""
    ex = Ex()
    move = michal_move(HR, IP)
    move['projects_v2_item']['updated_at'] = '2026-12-06T15:00:00Z'
    W.handle('projects_v2_item', move, ex=ex)
    assert ex.order[:2] == ['signal', 'cascade']
    assert ex.order.index('pr_of') > 1 and ('relay', 528) in ex.order
    assert ('comments', '2026-12-06T15:00:00Z', False) in ex.order  # tangentswarm #210: before the move only
    assert W.PROMOTED_WOKEN == []


def bot_move(frm, to, who='tangentcode-minbot'):
    m = michal_move(frm, to)
    m['sender'] = {'login': who}
    m['projects_v2_item']['updated_at'] = '2026-12-06T15:00:00Z'
    return m


def test_the_owner_bot_sending_a_ready_pr_back_relays_its_comments_before_the_move():
    """tangentswarm #210 item 5: Ready -> In Progress is the board owner bot sending the PR
    back. It comments first, then moves; the comments since the head and before the move go
    to the worker, from any author but Codex and the swarm itself."""
    assert [a.kind for a in W.classify('projects_v2_item', bot_move(RD, IP))] == ['cascade', 'sendback', 'draft']
    ex = Ex(col=IP)
    ex.said = [{'author': {'login': 'tangentcode-minbot'}, 'body': 'The button is gone on staging.'}]
    W.handle('projects_v2_item', bot_move(RD, IP), ex=ex)
    assert ('comments', '2026-12-06T15:00:00Z', True) in ex.order and ('relay', 528) in ex.order


def test_a_ready_to_in_progress_move_with_no_comment_is_the_swarms_own_and_not_relayed_again():
    ex = Ex(col=IP)
    W.handle('projects_v2_item', bot_move(RD, IP), ex=ex)
    assert not any(isinstance(o, tuple) and o[0] == 'relay' for o in ex.order)


def test_a_human_comment_already_sent_by_the_comment_relay_is_not_sent_again():
    """A person's comment on a platform PR is relayed when it is posted (issue_comment); the
    send-back relays only what that path skips: a bot's comment."""
    ex = Ex(col=IP)
    ex.said = [{'author': {'login': 'someone'}, 'body': 'Please fix the title.'},
               {'author': {'login': 'chatgpt-codex-connector[bot]'}, 'body': 'Codex review'}]
    W.handle('projects_v2_item', bot_move(RD, IP), ex=ex)
    assert not any(isinstance(o, tuple) and o[0] == 'relay' for o in ex.order)
    assert W.comment_relayed(W.REPO, {'author': {'login': 'someone'}, 'body': 'x'})
    assert not W.comment_relayed(W.REPO, {'author': {'login': 'tangentcode-minbot'}, 'body': 'x'})
    assert not W.comment_relayed(W.REPO, {'author': {'login': 'methbot[bot]'}, 'body': 'x'})
    assert not W.comment_relayed('tangentcode/tangentswarm', {'author': {'login': W.MICHAL}, 'body': 'x'})


@pytest.mark.parametrize('to', [board.DONE, ST, RD, board.NEEDS_INPUT])
def test_any_other_move_out_of_human_review_wakes_swarm_promoted(to):
    ex = Ex()
    W.handle('projects_v2_item', michal_move(HR, to), ex=ex)
    # tangentswarm #176: a move into Needs Input also starts a new question, after the refill
    # tangentswarm #266: and the PR becomes a draft (a second pr_of: the 'draft' action)
    # tangentswarm #787: a move into Done reads its item for the Done labels ('done_labels')
    assert ex.order == ['signal', 'cascade'] + (['pr_of', 'pr_of'] if to == board.NEEDS_INPUT else []) + \
        (['pr_of'] if to == board.DONE else [])


def test_a_move_that_frees_no_human_review_slot_sends_no_signal():
    ex = Ex()
    W.handle('projects_v2_item', michal_move(ST, board.DONE), ex=ex)
    assert ex.order == ['cascade', 'pr_of']  # tangentswarm #787: then the Done labels ('done_labels')


@pytest.mark.parametrize('col,cascade', [(HR, True), (ST, True), (IP, False)])
def test_a_close_without_a_merge_wakes_first_and_restocks_a_freed_slot(col, cascade):
    ex = Ex(col=col)
    W.handle('pull_request', {'action': 'closed', 'repository': {'full_name': W.REPO},
                              'pull_request': {'number': 9, 'merged': False, 'base': {'ref': 'main'}}}, ex=ex)
    assert ex.order[0] == 'signal'
    assert ('cascade' in ex.order) is cascade


def test_a_close_on_another_board_sends_no_signal():
    ex = Ex(col=HR)
    ex.run(W.Action('closed', 9, args={'repo': 'tangentcode/tangentswarm'}))
    assert 'signal' not in ex.order


# -- 3. Ready -> Staging: no gate re-run ---------------------------------------------------------

SHOT = 'https://github.com/user-attachments/assets/0f0e0d0c-0b0a-0908-0706-050403020100'
# tangentswarm #167: the PR body template with one step
TEMPLATE_BODY = prbody.template(1).replace(f'<!-- {prbody.HINTS[prbody.STEPS]} -->', '1. Open work.pawntakesworld.com/play.')
GOOD_BODY = f'{TEMPLATE_BODY}\n![page]({SHOT})\n'


pytestmark = pytest.mark.usefixtures('codex_reads')  # tangentswarm #154: conftest.py


class G(dict):
    def __init__(self, files=('web/a.ts',), served='w' * 40, body=GOOD_BODY):
        super().__init__()
        self.moves, self.logged, self.tools, self.fetched, self.fresh = [], [], [], [], {}
        self.update(move=lambda item, col: self.moves.append((item, col)), OPT={ST: 'x', HR: 'y'},
                    log=lambda *a: self.logged.append(a), gql=None,
                    fetch=lambda n, refresh=False: self.fetched.append(refresh) or {
                        'number': n, 'body': body, 'files': {'nodes': [{'path': f} for f in files]},
                        'state': 'OPEN', 'isDraft': False, 'headRefOid': f'{n:040d}',
                        'commits': {'nodes': [{'commit': {'committedDate': '2026-11-17T17:00:00Z'}}]}, **self.fresh},
                    evaluate=lambda pr, **k: pytest.fail('no gate re-run for a pre-merged Ready PR'),
                    list_hr_prs=lambda refresh=False: pytest.fail('no Human Review read'),
                    served_all=lambda: [('ptw', 'work.pawntakesworld.com', served, None)],
                    contains=lambda a, b: False, work_broken=lambda gc: None,
                    merge_tree_clean=lambda d, a, b: True)


class Scratch:
    """hr-gate's scratch repo: main is a SHA, so no git runs (Flow.sha_of is stubbed)."""
    dir, main = '/no-such-scratch', 'a' * 40

    def __init__(self, fail=None):
        self.fail, self.ensured = fail, []

    def ensure_main(self):
        if self.fail:
            raise self.fail

    def ensure(self, *shas):
        self.ensured += shas


def pull(n=7, **kw):
    d = dict(pr=n, head=f'{n:040d}', branch=f'b{n}', item=f'I{n}', tip='v' * 40, work='w' * 40, started=10_000,
             pre_merged=True)
    d.update(kw)
    flow.save_pull(d)
    return d


def make(g, dry=False):
    f = flow.Flow(dry_run=dry, out=lambda line: None, g=g, now=lambda: 10_000)
    f.sha_of = lambda scratch, ref: ref
    f.tool = lambda argv: pytest.fail(f'no tool run: {argv}')
    return f


# -- 4. the staging deploy starts at once ------------------------------------------------------

def test_the_start_is_exactly_the_allowed_sudo_line():
    seen = []
    ok = stagingdeploy.REAL_START('work abc', sh=lambda *a, **k: seen.append(a) or subprocess.CompletedProcess(a, 0, '', ''))
    # tangentswarm #618: the tcode receiver's reconcile unit, never ptw-staging-deploy
    assert seen == [('sudo', '-n', '/usr/bin/systemctl', 'start', '--no-block', 'deploy-hook-reconcile.service')]
    assert ok == 'started deploy-hook-reconcile (work abc)'
    assert stagingdeploy.SITE == 'ptw'  # the Merging place still waits on PTW's .deploy-sha


def test_a_failed_start_never_raises_and_says_the_timer_deploys(monkeypatch):
    bad = stagingdeploy.REAL_START('x', sh=lambda *a, **k: subprocess.CompletedProcess(a, 1, '', 'a password is required'))
    assert 'rc=1' in bad and 'password' in bad and 'timer' in bad

    def boom(*a, **k):
        raise OSError('no sudo')
    assert 'OSError' in stagingdeploy.REAL_START('x', sh=boom)
    monkeypatch.setenv('SWARM_STAGING_DEPLOY_START', '0')
    assert 'off' in stagingdeploy.REAL_START('x', sh=lambda *a, **k: pytest.fail('turned off'))


def test_each_push_to_work_starts_the_deploy(monkeypatch):
    pushed = []

    def git(scratch, *args, check=True):
        if args[0] == 'push':
            pushed.append(args[-1])
        return subprocess.CompletedProcess(args, 0, 'c' * 40 + '\n', '')
    monkeypatch.setattr(flow, 'git', git)
    monkeypatch.setattr(flow, 'merge_commit', lambda scratch, a, b, msg, why=None: 'm' * 40)
    f = flow.Flow(dry_run=False, out=lambda line: None, g={'origin_url': lambda: 'o'}, now=lambda: 1)
    monkeypatch.setattr(f, 'fetch_work', lambda scratch: 'w' * 40)
    monkeypatch.setattr(f, 'onto', lambda scratch, base, tip, msg: 't' * 40)
    monkeypatch.setattr(f, 'work_commit', lambda scratch, work, tree, tips, msg: 'p' * 40)

    f.merge_into_work(None, 7, 'v' * 40, 'b7', pre_merged=True, fm=('k', 'fm', None))
    assert pushed == ['p' * 40 + ':refs/heads/work'] and len(stagingdeploy.STARTED) == 1
    monkeypatch.setattr(flow, 'git', lambda scratch, *a, check=True: (
        pushed.append(a[-1]) if a[0] == 'push' else None) or subprocess.CompletedProcess(a, 1, '', ''))
    f.merge_into_work(None, 8, 'v' * 40, 'b8')  # a plain tip that is not in work yet
    assert len(stagingdeploy.STARTED) == 2 and 'work mmmmmmmm: #8' in stagingdeploy.STARTED[-1]


def test_a_dry_run_push_starts_nothing(monkeypatch):
    monkeypatch.setattr(flow, 'git', lambda scratch, *a, check=True: subprocess.CompletedProcess(a, 1, '', ''))
    monkeypatch.setattr(flow, 'merge_commit', lambda scratch, a, b, msg, why=None: 'm' * 40)
    f = flow.Flow(dry_run=True, out=lambda line: None, g={'origin_url': lambda: 'o'}, now=lambda: 1)
    monkeypatch.setattr(f, 'fetch_work', lambda scratch: 'w' * 40)
    f.merge_into_work(None, 8, 'v' * 40, 'b8')
    assert stagingdeploy.STARTED == []


def watcher(sites):
    p = P.Promoter(g={'served_all': lambda: [(k, f'{k}.example', v, None) for k, v in sites.items()]})
    queued, poked = [], []
    p.queue_cascade = lambda why, now=None: queued.append(why)
    p.poke = lambda: poked.append(1)
    return p, queued, poked


def test_a_deploy_end_with_a_pull_in_flight_queues_the_cascade_and_wakes_the_loop_at_once():
    """2026-11-17: 25 s from the new .deploy-sha to the cascade (the next 30 s poll)."""
    sites = {'ptw': 'a' * 40, 'work': 'a' * 40}
    p, queued, poked = watcher(sites)
    work = lambda: 'a' * 40  # noqa: E731
    p.deploy_watch(work_sha=work)  # the first look
    flow.save_pull(dict(pr=9, head='9' * 40, work='b' * 40, started=0))
    queued.clear(), poked.clear()
    assert p.deploy_watch(work_sha=work) == [] and queued == []  # nothing changed
    sites['ptw'] = 'b' * 40
    p.deploy_watch(work_sha=lambda: 'b' * 40)
    assert len(queued) == 1 and 'ptw bbbbbbbb' in queued[0] and poked == [1]
    assert stagingdeploy.STARTED == []  # ptw serves origin work: no start


def test_a_deploy_that_ended_behind_origin_work_is_started_again_once():
    """cornerbot 2026-11-17 1:07 PM ET: a start during a running deploy is a no-op, so when that
    deploy ends and origin work moved past what it built, the swarm starts the unit again."""
    sites = {'ptw': 'a' * 40}
    p, queued, poked = watcher(sites)
    started = []
    start = lambda why: started.append(why) or 'started (test)'  # noqa: E731
    p.deploy_watch(work_sha=lambda: 'c' * 40, start=start)  # the first look: never a start
    assert started == []
    sites['ptw'] = 'b' * 40  # a deploy ended, but work is at c
    p.deploy_watch(work_sha=lambda: 'c' * 40, start=start)
    assert len(started) == 1 and 'origin work is cccccccc' in started[0]
    sites['ptw'] = 'd' * 40  # another end, still behind the same work: no second start
    p.deploy_watch(work_sha=lambda: 'c' * 40, start=start)
    assert len(started) == 1
    sites['ptw'] = 'c' * 40
    p.deploy_watch(work_sha=lambda: 'c' * 40, start=start)
    assert len(started) == 1


EACH_SECOND_PASSES = ('reload_boards', 'limit_work', 'retry_drafts', 'retry_ready_asks', 'retry_failed_asks', 'retry_tslaunch', 'retry_ready_wakes', 'retry_blocked', 'retry_p6held',
                      'p6_pull', 'retry_prestaging', 'keep_tmux', 'retry_wakes', 'park_idle_workers', 'poll_cursor',
                      'poll_cloud', 'cleanup_pass')


def test_the_each_second_thread_runs_the_deploy_watch(monkeypatch):
    """tangentswarm #470: every other pass is a fake here. The real retry_blocked ran a full
    blocked sweep against the live GitHub API (76 minbot calls per deploy test run), and the
    real cleanup_pass started a merge-cleanup thread."""
    p = P.Promoter(g={}, dry_run=False)
    ran = []
    monkeypatch.setattr(p, 'deploy_watch', lambda: ran.append('deploy_watch'))
    for name in EACH_SECOND_PASSES:
        monkeypatch.setattr(p, name, lambda name=name: ran.append(name))
    p.events = type('E', (), {'mn_pending': False, 'poll': lambda self: []})()
    p.each_second()
    assert ran == ['deploy_watch', *EACH_SECOND_PASSES]


def test_the_deploy_watch_reads_the_deploy_sha_files_only(tmp_path):
    """Every second: never hr-gate's served_all (it runs git in each checkout)."""
    (tmp_path / 'ptw.sha').write_text('a' * 40 + '\n')
    g = {'SITES': {'ptw': ('work.pawntakesworld.com', str(tmp_path / 'ptw.sha'), '/x'),
                   'work': ('work.example', str(tmp_path / 'missing'), '/y')},
         'served_all': lambda: pytest.fail('no git per second')}
    p = P.Promoter(g=g)
    assert p.deploy_shas() == [('ptw', 'work.pawntakesworld.com', 'a' * 40, None),
                               ('work', 'work.example', None, f"cannot read {tmp_path / 'missing'}: No such file or directory")]
    assert p.deploy_watch(work_sha=lambda: 'a' * 40) == [] and p.deploy_seen == 'a' * 40


@pytest.mark.parametrize('who', ['github-actions[bot]', 'github-actions', 'codecov[bot]', 'Codecov',
                                 'chatgpt-codex-connector[bot]', 'chatgpt-codex-connector'])
def test_ci_and_codex_comments_are_never_a_send_back_reason_with_or_without_the_bot_suffix(who):
    """Codex on PR #233: NOT_REVIEWERS held the bare names, and REST logins keep "[bot]", so a
    CI comment was relayed as the owner bot's reason. Both login forms are excluded now."""
    full = {'commits': {'nodes': [{'commit': {'committedDate': '2026-12-06T10:00:00Z'}}]},
            'comments': {'nodes': [{'author': {'login': who}, 'body': 'Coverage 91%',
                                    'createdAt': '2026-12-06T11:00:00Z'},
                                   {'author': {'login': 'tangentcode-minbot'}, 'body': 'Sent back: the button is gone.',
                                    'createdAt': '2026-12-06T11:01:00Z'}]}}
    ex = W.Executor(g={'gql': lambda q, **v: {'repository': {'pullRequest': full}}}, sh=lambda argv: '',
                    cascade=lambda: 'queued', give=lambda n, text: (True, 'sent'), wake_post=lambda payload: None,
                    signal_promoted=lambda: 'woken')
    ex.pr_full = lambda n: pytest.fail('the send-back read needs the author type: not pr_full')
    got = ex.comments_since_head(5, before='2026-12-06T12:00:00Z', anyone=True)
    assert [c['author']['login'] for c in got] == ['tangentcode-minbot']
    assert W.bare_login({'login': who}) in W.NOT_REVIEWERS


def test_a_bare_app_login_from_graphql_is_still_a_bot_so_its_send_back_reason_is_relayed():
    """Codex on PR #233: GraphQL gives an app's login with no "[bot]" suffix (methbot). The
    comment relay skips it (REST: methbot[bot]), so the send-back must relay it. The author
    type (Bot) says it is an app; the send-back read asks for it."""
    bot = {'author': {'__typename': 'Bot', 'login': 'methbot'}, 'body': 'x'}
    person = {'author': {'__typename': 'User', 'login': 'methbot'}, 'body': 'x'}
    assert not W.comment_relayed('tangentcode/tangentswarm', bot)
    assert W.comment_relayed('tangentcode/tangentswarm', person)
    asked = []
    full = {'commits': {'nodes': [{'commit': {'committedDate': '2026-12-06T10:00:00Z'}}]},
            'comments': {'nodes': [dict(bot, createdAt='2026-12-06T11:00:00Z', body='The page is blank.')]}}
    ex = W.Executor(g={'gql': lambda q, **v: asked.append(q) or {'repository': {'pullRequest': full}}},
                    sh=lambda argv: '', cascade=lambda: 'queued', give=lambda n, text: (True, 'sent'),
                    wake_post=lambda payload: None, signal_promoted=lambda: 'woken')
    got = ex.comments_since_head(5, before='2026-12-06T12:00:00Z', anyone=True)
    assert got and '__typename' in asked[0]
