"""tangentswarm #264: a flow-column PR belongs to exactly one Active issue (tangentswarm.oneactive),
and a closed issue leaves Active (active-gate; the swarm-webhook side is in test_webhook.py).
No network: every GitHub read is a dict, every write goes to a list."""
import threading

import pytest

from tangentswarm import board, oneactive as O
from tangentswarm import webhook as W

REPO = 'tangentcode/platform'
B = board.DEFAULT


def cards(col):
    return {'nodes': [{'id': f'ITEM-{col}', 'project': {'id': B.id}, 'fieldValueByName': {'name': col}}]} if col else \
        {'nodes': []}


def iss(n, col=board.ACTIVE, state='OPEN', labels=(), repo=REPO, events=(), reason=None):
    d = {'number': n, 'state': state, 'stateReason': reason, 'repository': {'nameWithOwner': repo},
         'labels': {'nodes': [{'name': l} for l in labels]}, 'projectItems': cards(col),
         'timelineItems': {'nodes': list(events)}}
    d['projectItems']['nodes'] and d['projectItems']['nodes'][0].update(id=f'ITEM{n}')
    return d


def pr(n=815, col=board.IN_PROGRESS, closes=(), branch='some-work', body='Work.', comments=(), draft=True,
       state='OPEN'):
    return {'number': n, 'state': state, 'isDraft': draft, 'headRefName': branch, 'body': body,
            'projectItems': {'nodes': [{'id': f'PRITEM{n}', 'project': {'id': B.id},
                                        'fieldValueByName': {'name': col}}]},
            'comments': {'nodes': [{'body': c} for c in comments]},
            'closingIssuesReferences': {'nodes': list(closes)}}


def dup_of(n, repo=REPO):
    return {'__typename': 'MarkedAsDuplicateEvent', 'canonical': {'__typename': 'Issue', 'number': n,
                                                                   'repository': {'nameWithOwner': repo}}}


def said(body):
    return {'__typename': 'IssueComment', 'body': body}


def judge(p, issues=None, launched=None):
    issues = issues or {}
    return O.judge(p, B, REPO, launched, lambda r, n: issues.get((r, n)))


# -- the verdict ------------------------------------------------------------------------------

def test_one_active_issue_is_ok():
    assert judge(pr(closes=[iss(802)]))['kind'] == 'ok'


def test_two_active_issues_keep_the_lowest_and_flag_the_extra():
    """platform #815 closes #802 and #803, both in Active."""
    v = judge(pr(closes=[iss(803), iss(802)]))
    assert v['kind'] == 'two' and v['keep'] == 802 and v['extra'] == [803]


def test_two_active_issues_keep_the_one_the_branch_or_launch_names():
    assert judge(pr(closes=[iss(802), iss(803)], branch='fix-thing-803'))['keep'] == 803
    assert judge(pr(closes=[iss(802), iss(803)]), launched=803)['keep'] == 803


def test_an_active_issue_is_kept_before_a_deferred_one():
    v = judge(pr(closes=[iss(700, col='Deferred'), iss(803)]))
    assert v['kind'] == 'two' and v['keep'] == 803 and v['extra'] == [700]


def test_a_closed_issue_refiled_by_a_duplicate_mark_retargets_the_pr():
    """platform #789 closes #765, closed and refiled; the new issue waits in Backlog."""
    old = iss(765, col=board.ACTIVE, state='CLOSED', events=[dup_of(900)])
    v = judge(pr(closes=[old]), {(REPO, 900): iss(900, col=board.BACKLOG)})
    assert v['kind'] == 'retarget' and v['old'] == [765] and v['new'] == 900 and v['col'] == board.BACKLOG


@pytest.mark.parametrize('text', ['Refiled as #900.', 'Closed: refiled as https://github.com/tangentcode/platform/issues/900',
                                  'Superseded by tangentcode/platform#900', 'Duplicate of #900'])
def test_a_refile_comment_retargets_the_pr(text):
    old = iss(765, col=None, state='CLOSED', events=[said('first #12'), said(text)])
    v = judge(pr(closes=[old]), {(REPO, 900): iss(900, col=board.TRIAGE)})
    assert v['kind'] == 'retarget' and v['new'] == 900


def test_a_refile_into_another_repo_goes_to_needs_input():
    """platform #765 was refiled as tangentswarm #247: a platform PR cannot close it here."""
    old = iss(765, state='CLOSED', events=[said('Refiled as tangentcode/tangentswarm#247')])
    v = judge(pr(closes=[old]))
    assert v['kind'] == 'needs_input' and 'tangentcode/tangentswarm#247' in v['why']


def test_a_closed_issue_with_no_refile_is_reopened():
    """tangentswarm #407 changed this rule: platform #789 closes #765, closed by hand while the
    PR was open. It was Needs Input (#264); now #765 is reopened and goes to Active."""
    v = judge(pr(n=789, closes=[iss(765, col=board.DONE, state='CLOSED')]))
    assert v['kind'] == 'reopen' and v['new'] == 765 and not v['link']


def test_a_closed_duplicate_with_no_refile_still_goes_to_needs_input():
    v = judge(pr(closes=[iss(765, state='CLOSED', reason='DUPLICATE')]))
    assert v['kind'] == 'needs_input' and 'no refiled issue' in v['why'] and 'duplicate' in v['why']


@pytest.mark.parametrize('new', [None, iss(900, state='CLOSED'), iss(900, col=None), iss(900, labels=['work2']),
                                 iss(900, col=board.IN_PROGRESS)])
def test_a_refile_to_an_unusable_issue_goes_to_needs_input(new):
    old = iss(765, state='CLOSED', events=[dup_of(900)])
    assert judge(pr(closes=[old]), {(REPO, 900): new})['kind'] == 'needs_input'


def test_no_closing_issue_takes_the_launch_record_issue():
    """tangentswarm #263: the launch record names the ticket; its issue may still be in Backlog."""
    v = judge(pr(), {(REPO, 264): iss(264, col=board.BACKLOG)}, launched=264)
    assert v['kind'] == 'fixes' and v['new'] == 264


@pytest.mark.parametrize('branch', ['issue-264', 'gh_264', '264-one-active', 'keep-exactly-one-active-264'])
def test_no_closing_issue_takes_an_active_issue_from_the_branch_name(branch):
    v = judge(pr(branch=branch), {(REPO, 264): iss(264)})
    assert v['kind'] == 'fixes' and v['new'] == 264


def test_a_branch_number_of_a_backlog_issue_is_not_taken():
    """A number in a branch name may be a version (python-3-12): only an Active issue counts."""
    v = judge(pr(branch='upgrade-python-12'), {(REPO, 12): iss(12, col=board.BACKLOG)})
    assert v['kind'] == 'needs_input' and 'not Active' in v['why']


def test_no_closing_issue_and_no_name_goes_to_needs_input():
    v = judge(pr(branch='keep-exactly-one-active'))
    assert v['kind'] == 'needs_input' and 'closes no issue' in v['why']


@pytest.mark.parametrize('col', [board.INBOX, board.TRIAGE, board.BACKLOG])
def test_an_open_issue_in_an_issue_column_is_left_to_active_gate(col):
    assert judge(pr(closes=[iss(802, col=col)]))['kind'] == 'skip'


def test_work2_only_and_non_flow_prs_are_skipped():
    assert judge(pr(closes=[iss(802, labels=['work2'])]))['kind'] == 'skip'
    assert judge(pr(col=board.DONE))['kind'] == 'skip'
    assert judge(pr(state='CLOSED'))['kind'] == 'skip'


def test_an_issue_of_another_repo_with_the_same_number_does_not_count():
    """Class 4: tangentswarm #802 in Active is not platform #802."""
    other = iss(803, repo='tangentcode/tangentswarm')
    assert judge(pr(closes=[iss(802), other]))['kind'] == 'ok'
    v = judge(pr(closes=[other]))
    assert v['kind'] == 'needs_input'


# -- the fixer --------------------------------------------------------------------------------

class World:
    """A fake GitHub: the PR and issue nodes, and the writes. A posted comment shows on the PR."""

    def __init__(self, p, issues=(), fail_move=False):
        self.pr, self.issues, self.fail_move = p, {i['number']: i for i in issues}, fail_move
        self.calls, self.moves, self.drafts, self.prs = [], [], [], set()

    def gql(self, q, **v):
        if q is O.PR_Q:
            return {'repository': {'pullRequest': self.pr}}
        assert q is O.ISSUE_Q
        if v['n'] in self.prs:  # a Refs line or a title may name a pull request
            return {'repository': {'issueOrPullRequest': {'__typename': 'PullRequest'}}}
        got = self.issues.get(v['n'])
        return {'repository': {'issueOrPullRequest': dict(got, __typename='Issue') if got else None}}

    def sh(self, argv):
        self.calls.append(argv)
        if argv[:3] == ['gh', 'pr', 'comment']:
            self.pr['comments']['nodes'].append({'body': argv[argv.index('--body') + 1]})
        if argv[:3] == ['gh', 'pr', 'edit']:
            self.pr['body'] = argv[argv.index('--body') + 1]
        if argv[:3] == ['gh', 'project', 'item-add']:
            return '{"id": "PRITEM815"}'
        return ''

    def move(self, item, col, n, kind):
        if self.fail_move:
            raise RuntimeError('board write failed')
        self.moves.append((n, col, kind))
        node = self.pr if kind == 'pr' else self.issues[n]
        node['projectItems']['nodes'][0]['fieldValueByName'] = {'name': col}

    def fixer(self, dry=False):
        return O.Fixer({'gql': self.gql}, self.sh, dry=dry, move=self.move, make_draft=self.drafts.append)

    def comments(self):
        return [c for c in self.calls if c[:3] == ['gh', 'pr', 'comment']]


@pytest.fixture(autouse=True)
def lock_path(tmp_path, monkeypatch):
    monkeypatch.setattr(O, 'LOCK', tmp_path / 'one-active.lock')


def test_two_active_issues_send_the_pr_to_needs_input_with_one_question():
    w = World(pr(closes=[iss(802), iss(803)], draft=False))
    v = w.fixer().check(815)
    assert v['kind'] == 'two'
    assert w.moves == [(815, board.NEEDS_INPUT, 'pr')] and w.drafts == [815]
    (c,) = w.comments()
    body = c[c.index('--body') + 1]
    assert '<!-- swarm-one-active two 802 803 -->' in body and '<!-- swarm-needs-input -->' in body
    assert 'Keep #802' in body and W.ours(body)


def test_a_second_pass_and_a_duplicate_event_do_nothing_again():
    """Class 5: the same verdict twice (tick and webhook) posts and moves once. When Michal moves
    the card back to In Progress, his decision stands."""
    w = World(pr(closes=[iss(802), iss(803)]))
    w.fixer().check(815)
    w.pr['projectItems']['nodes'][0]['fieldValueByName'] = {'name': board.IN_PROGRESS}
    v = w.fixer().check(815)
    assert v.get('done_before') and len(w.comments()) == 1 and len(w.moves) == 1


def test_a_failed_move_records_nothing_and_the_next_pass_tries_again():
    """Class 3: the comment is the record; it is posted only after the move worked."""
    w = World(pr(closes=[iss(802), iss(803)]), fail_move=True)
    with pytest.raises(RuntimeError):
        w.fixer().check(815)
    assert w.comments() == []
    w.fail_move = False
    w.fixer().check(815)
    assert w.moves == [(815, board.NEEDS_INPUT, 'pr')] and len(w.comments()) == 1


@pytest.mark.parametrize('col', [board.STAGING, board.HUMAN_REVIEW, board.NEEDS_INPUT])
def test_a_pr_in_staging_human_review_or_needs_input_gets_the_comment_only(col):
    w = World(pr(col=col, closes=[iss(802), iss(803)]))
    w.fixer().check(815)
    assert w.moves == [] and len(w.comments()) == 1


def test_a_refiled_issue_retargets_the_pr_and_its_new_issue_goes_active():
    old = iss(765, state='CLOSED', events=[dup_of(900)])
    w = World(pr(n=789, closes=[old], body='Fixes #765'), [iss(900, col=board.BACKLOG)])
    v = w.fixer().check(789)
    assert v['kind'] == 'retarget'
    assert w.pr['body'] == 'Fixes #765\n\nFixes #900 (refiled from #765)\n'
    assert w.moves == [(900, board.ACTIVE, 'issue')]
    assert len(w.comments()) == 1


def test_a_pr_with_no_issue_gets_the_fixes_line_of_its_launch_record():
    w = World(pr(n=835, branch='some-work'), [iss(264, col=board.BACKLOG)])
    v = w.fixer().check(835, launched=264)
    assert v['kind'] == 'fixes' and 'Fixes #264' in w.pr['body'] and w.moves == [(264, board.ACTIVE, 'issue')]


def test_the_dry_run_writes_nothing():
    w = World(pr(closes=[iss(802), iss(803)]))
    v = w.fixer(dry=True).check(815)
    assert w.calls == [] and w.moves == [] and any('would' in d for d in v['did'])


def test_the_fixer_acts_on_a_fresh_read_not_the_snapshot():
    """Class 1: the snapshot showed two Active issues; one card moved since. The fresh read wins."""
    snap = {'prs': [snap_pr(815, board.IN_PROGRESS, [802, 803])],
            'issues': [snap_issue(802, board.ACTIVE), snap_issue(803, board.ACTIVE)]}
    w = World(pr(closes=[iss(802), iss(803, col=board.BACKLOG)]))
    done = O.run({'gql': w.gql}, w.sh, snap, fixer=w.fixer(), launched={})
    assert [(n, v['kind']) for n, v in done] == [(815, 'ok')]
    assert w.calls == [] and w.moves == []


def test_two_fixers_at_once_act_once():
    """Class 2: the tick and the webhook check the same PR at the same time: one lock, one act."""
    w = World(pr(closes=[iss(802), iss(803)]))
    real_move, gate = w.move, threading.Event()

    def slow_move(*a):
        gate.wait(2)
        real_move(*a)
    w.move = slow_move
    out = []
    ts = [threading.Thread(target=lambda: out.append(w.fixer().check(815))) for _ in range(2)]
    for t in ts:
        t.start()
    gate.set()
    for t in ts:
        t.join(5)
    assert len(w.moves) == 1 and len(w.comments()) == 1
    assert sorted(bool(v.get('done_before')) for v in out) == [False, True]


# -- the board pass ---------------------------------------------------------------------------

def snap_pr(n, col, closes, repo=REPO):
    return {'id': f'PRITEM{n}', 'fieldValueByName': {'name': col},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': 'OPEN', 'repository': {'nameWithOwner': repo},
                        'closingIssuesReferences': {'nodes': [{'number': i, 'repository': {'nameWithOwner': REPO}}
                                                              for i in closes]}}}


def snap_issue(n, col):
    return {'id': f'ITEM{n}', 'fieldValueByName': {'name': col},
            'content': {'__typename': 'Issue', 'number': n, 'state': 'OPEN', 'repository': {'nameWithOwner': REPO}}}


def test_suspects_are_the_flow_prs_without_exactly_one_active_issue():
    snap = {'prs': [snap_pr(1, board.IN_PROGRESS, [10]),          # one Active: fine
                    snap_pr(2, board.AUTO_REVIEW, [10, 11]),      # two
                    snap_pr(3, board.READY, []),                  # none
                    snap_pr(4, board.READY, [12]),                # closed or refiled issue
                    snap_pr(5, board.DONE, []),                   # not a flow column
                    snap_pr(6, board.NEEDS_INPUT, [])],
            'issues': [snap_issue(10, board.ACTIVE), snap_issue(11, board.ACTIVE)]}
    assert O.suspects(snap) == [2, 3, 4, 6]


def test_an_error_on_one_pr_does_not_stop_the_pass():
    snap = {'prs': [snap_pr(2, board.AUTO_REVIEW, []), snap_pr(3, board.AUTO_REVIEW, [])], 'issues': []}

    class Boom:
        def check(self, n, launched=None):
            if n == 2:
                raise RuntimeError('read failed')
            return dict(kind='ok', did=[])

        def say(self, line):
            pass
    done = O.run({}, None, snap, fixer=Boom(), launched={})
    assert [(n, v['kind']) for n, v in done] == [(2, 'error'), (3, 'ok')]


def test_launched_issues_reads_the_unstarted_records():
    st = {'unstarted': {'835': {'issue': 264}, '836': {'branch': 'x'}, 'bad': {'issue': 1}}}
    assert O.launched_issues(st) == {835: 264}


# -- swarm-webhook: at open and before Auto Review ----------------------------------------------

class Hook(W.Executor):
    def __init__(self, world, col=board.IN_PROGRESS):
        super().__init__(g={'gql': world.gql, 'fetch': lambda n, refresh=False: dict(world.pr, headRefOid='a' * 40)},
                         sh=world.sh, enqueue=lambda argv, by='': None, cascade=lambda: 'queued')
        self.col = col

    def card(self, n):
        return ('PRITEM815', self.col)


@pytest.fixture
def hook_world(monkeypatch):
    def make(p, issues=()):
        w = World(p, issues)
        monkeypatch.setattr(board, 'move_card', lambda g, item, col, sh=None, *, n, b=None, repo=None, kind='pr',
                            frm=None, **kw: w.move(item, col, n, kind))
        monkeypatch.setattr(board, 'make_draft', lambda n, repo, sh=None: w.drafts.append(n))
        monkeypatch.setattr(O, 'launched_issues', lambda st=None: {})
        return w
    return make


def test_a_handoff_with_no_issue_goes_to_needs_input_not_auto_review(hook_world):
    """tangentswarm #263: a PR with no closing issue never reaches Auto Review."""
    w = hook_world(pr(draft=False))
    ex = Hook(w)
    ex.run(W.Action('handoff', 815, 'ready for review', {'head': 'a' * 40}))
    assert ex.errors == []
    assert w.moves == [(815, board.NEEDS_INPUT, 'pr')]
    assert not any(c[:3] == ['gh', 'pr', 'ready'] for c in w.calls)
    assert any('not moved to Auto Review' in d for d in ex.done)


def test_a_handoff_with_one_active_issue_goes_to_auto_review(hook_world, monkeypatch):
    w = hook_world(pr(closes=[iss(802)], draft=False))
    ex = Hook(w)
    monkeypatch.setattr(ex, 'ask_codex', lambda *a, **k: None)
    ex.run(W.Action('handoff', 815, 'ready for review', {'head': 'a' * 40}))
    assert ex.errors == [] and w.moves == [(815, board.AUTO_REVIEW, 'pr')]


def test_a_handoff_after_michal_kept_the_pr_goes_to_auto_review(hook_world, monkeypatch):
    """The flag was posted and Michal moved the card back: his decision stands."""
    w = hook_world(pr(closes=[iss(802), iss(803)], draft=False,
                      comments=['<!-- swarm-one-active two 802 803 -->\nasked']))
    ex = Hook(w)
    monkeypatch.setattr(ex, 'ask_codex', lambda *a, **k: None)
    ex.run(W.Action('handoff', 815, 'ready for review', {'head': 'a' * 40}))
    assert w.moves == [(815, board.AUTO_REVIEW, 'pr')]


def test_a_failed_comment_after_the_gate_move_never_reaches_auto_review(hook_world, monkeypatch):
    """Codex on PR #306: the gate moved the PR to Needs Input, then its comment failed. The
    handoff must stop, not move the PR back to Auto Review."""
    w = hook_world(pr(closes=[iss(802), iss(803)], draft=False))
    real_sh = w.sh

    def sh(argv):
        if argv[:3] == ['gh', 'pr', 'comment']:
            raise RuntimeError('comment failed')
        return real_sh(argv)
    ex = Hook(w)
    ex.sh = sh
    monkeypatch.setattr(ex, 'ask_codex', lambda *a, **k: None)
    ex.run(W.Action('handoff', 815, 'ready for review', {'head': 'a' * 40}))
    assert w.moves == [(815, board.NEEDS_INPUT, 'pr')]
    assert any('not moved to Auto Review' in d for d in ex.done)


def test_a_new_pr_with_two_active_issues_is_flagged_at_open(hook_world):
    w = hook_world(pr(closes=[iss(802), iss(803)]))
    ex = Hook(w, col=None)
    ex.card = lambda n: (None, None)
    ex.run(W.Action('card', 815, 'opened', {'what': 'pr', 'draft': True}))
    assert ex.errors == []
    assert (815, board.IN_PROGRESS, 'pr') in w.moves and (815, board.NEEDS_INPUT, 'pr') in w.moves
    assert len(w.comments()) == 1


# -- active-gate: a closed Active issue goes to Done or Canceled ---------------------------------

@pytest.mark.parametrize('reason, to', [('COMPLETED', 'Done'), (None, 'Done'), ('NOT_PLANNED', 'Canceled'),
                                        ('DUPLICATE', 'Canceled')])
def test_active_gate_moves_a_closed_active_issue_by_its_reason(tmp_path, monkeypatch, reason, to):
    import test_active_gate as T
    g = _load_gate(tmp_path, monkeypatch)
    closed = T.issue(765, state='CLOSED', prs=[789])
    closed['stateReason'] = reason
    T.board(g, {765: ('Active', closed)}, {789: 'In Progress'})
    g.main(['--sweep', '--demote'])
    assert g.moves == [('ITEM765', to)]


def _load_gate(tmp_path, monkeypatch):
    import importlib.machinery
    import importlib.util
    import test_active_gate as T
    loader = importlib.machinery.SourceFileLoader('active_gate_264', str(T.SCRIPT))
    g = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    loader.exec_module(g)
    g.LOCK, g.LOG = str(tmp_path / 'ag.lock'), str(tmp_path / 'ag.log')
    g.items, g.issues, g.moves = [], {}, []

    def no_network(*a, **k):
        raise AssertionError(f'network call in a test: {a}')
    g.gql = g.sh = g.add_to_project = no_network
    g._labels = lambda: T.Labels()
    g.project_items = lambda: list(g.items)
    g.fetch_issue = lambda n: g.issues[n]
    g.move = lambda item, status: g.moves.append((item, status))
    return g


# -- Codex on PR #306: the Triage hold, and the issue read again before its move ---------------

def test_a_human_review_issue_in_triage_is_never_taken():
    """tangentswarm #220: only Michal moves a human-review issue out of Triage."""
    old = iss(765, state='CLOSED', events=[dup_of(900)])
    held = iss(900, col=board.TRIAGE, labels=['human-review'])
    v = judge(pr(closes=[old]), {(REPO, 900): held})
    assert v['kind'] == 'needs_input' and 'only Michal' in v['why']
    v = judge(pr(), {(REPO, 900): held}, launched=900)
    assert v['kind'] == 'needs_input' and 'only Michal' in v['why']


def test_a_human_review_issue_out_of_triage_can_be_taken():
    old = iss(765, state='CLOSED', events=[dup_of(900)])
    v = judge(pr(closes=[old]), {(REPO, 900): iss(900, col=board.BACKLOG, labels=['human-review'])})
    assert v['kind'] == 'retarget'


@pytest.mark.parametrize('change', ['closed', 'triage-hold', 'pr-column'])
def test_the_issue_is_read_again_before_its_active_move(change):
    """Class 1: the refile target changes while the body edit runs: no move, no comment, so the
    next pass judges the PR again."""
    old = iss(765, state='CLOSED', events=[dup_of(900)])
    w = World(pr(n=789, closes=[old], body='Fixes #765'), [iss(900, col=board.BACKLOG)])
    real_sh = w.sh

    def sh(argv):
        out = real_sh(argv)
        if argv[:3] == ['gh', 'pr', 'edit']:
            new = w.issues[900]
            if change == 'closed':
                new['state'] = 'CLOSED'
            else:
                col = board.TRIAGE if change == 'triage-hold' else board.IN_PROGRESS
                new['labels'] = {'nodes': [{'name': 'human-review'}]}
                new['projectItems']['nodes'][0]['fieldValueByName'] = {'name': col}
        return out
    w.sh = sh
    v = w.fixer().check(789)
    # Codex on PR #422: the link this pass added is taken out again (it was left in before)
    assert v['kind'] == 'retarget' and w.pr['body'] == 'Fixes #765' and v['incomplete']
    assert any(c[:3] == ['gh', 'pr', 'edit'] and 'Fixes #900' in c[-1] for c in w.calls)
    assert w.moves == [] and w.comments() == []
    assert any('not moved to Active' in d for d in v['did'])


# -- tangentswarm #407: derive the issue, reopen a closed one, file one -------------------------

def tpr(title='', **kw):
    p = pr(**kw)
    p['title'] = title
    return p


def taken(issue, *prs, repo=REPO):
    issue['closedByPullRequestsReferences'] = {'nodes': [{'number': n, 'repository': {'nameWithOwner': repo}}
                                                         for n in prs]}
    return issue


@pytest.mark.parametrize('text,want', [
    ('Refs #693, #743', [693, 743]),
    ('Work.\n\nRefs #608', [608]),
    ('Ref: tangentcode/platform#12 and #13', [12, 13]),
    ('See also https://github.com/tangentcode/platform/issues/9.', [9]),
    ('Part of #5 & #6', [5, 6]),
    ('Refs tangentcode/tangentswarm#4', []),          # class 4: another repo's #4 is not ours
    ('Fixed it in 3 steps. #2 was hard.', []),         # a bare #N is not a Refs line
])
def test_named_refs_reads_the_refs_lines_of_this_repo(text, want):
    assert O.named_refs(text, REPO) == want


def test_refs_takes_the_first_open_issue_no_other_pr_closes():
    """platform #783: "Refs #693, #743". #693 has its own PR; #743 waits in Backlog."""
    issues = {(REPO, 693): taken(iss(693), 700), (REPO, 743): iss(743, col=board.BACKLOG)}
    v = judge(tpr(n=783, body='Refs #693, #743'), issues)
    assert v['kind'] == 'fixes' and v['new'] == 743 and v['line'] == 'Closes #743'


def test_refs_to_a_closed_issue_reopens_it():
    """platform #835: "Refs #608", and #608 is closed."""
    v = judge(tpr(n=835, body='Refs #608'), {(REPO, 608): iss(608, col=board.DONE, state='CLOSED')})
    assert v['kind'] == 'reopen' and v['new'] == 608 and v['link']


def test_an_open_refs_issue_wins_over_a_closed_one_named_first():
    issues = {(REPO, 608): iss(608, state='CLOSED'), (REPO, 609): iss(609, col=board.TRIAGE)}
    v = judge(tpr(body='Refs #608, #609'), issues)
    assert v['kind'] == 'fixes' and v['new'] == 609


def test_the_title_names_the_issue():
    v = judge(tpr('Fix the board sweep (#760)'), {(REPO, 760): iss(760, col=board.BACKLOG)})
    assert v['kind'] == 'fixes' and v['new'] == 760 and v['line'] == 'Closes #760'


def test_a_refs_issue_with_no_card_is_taken_and_added_later():
    v = judge(tpr(body='Refs #761'), {(REPO, 761): iss(761, col=None)})
    assert v['kind'] == 'fixes' and v['new'] == 761 and v['item'] is None


def test_no_name_at_all_files_an_issue():
    """platform #782: no closing link, no Refs line, no number in the title or branch."""
    v = judge(tpr('Show the queue age on the card', n=782))
    assert v['kind'] == 'file'


def test_a_refs_issue_that_was_not_found_or_is_in_another_repo_files_an_issue():
    assert judge(tpr('Some work', body='Refs #999'))['kind'] == 'file'
    assert judge(tpr('Some work', body='Refs tangentcode/tangentswarm#5'))['kind'] == 'file'


def test_a_closed_launch_record_issue_is_reopened_before_a_refs_issue():
    issues = {(REPO, 264): iss(264, col=board.DONE, state='CLOSED'), (REPO, 743): iss(743, col=board.BACKLOG)}
    v = judge(tpr(body='Refs #743'), issues, launched=264)
    assert v['kind'] == 'reopen' and v['new'] == 264 and v['link']


def test_an_unusable_launch_record_issue_goes_to_needs_input_not_to_a_refs_issue():
    issues = {(REPO, 264): iss(264, col=board.IN_PROGRESS), (REPO, 743): iss(743, col=board.BACKLOG)}
    v = judge(tpr('Some work', body='Refs #743'), issues, launched=264)
    assert v['kind'] == 'needs_input' and 'launch record' in v['why']


def test_a_branch_issue_not_in_active_gives_way_to_a_refs_issue():
    issues = {(REPO, 12): iss(12, col=board.BACKLOG), (REPO, 743): iss(743, col=board.BACKLOG)}
    v = judge(tpr(body='Refs #743', branch='upgrade-python-12'), issues)
    assert v['kind'] == 'fixes' and v['new'] == 743


def test_a_branch_issue_not_in_active_and_nothing_else_goes_to_needs_input_not_a_filed_issue():
    v = judge(tpr('Upgrade python', branch='upgrade-python-12'), {(REPO, 12): iss(12, col=board.BACKLOG)})
    assert v['kind'] == 'needs_input'


def test_a_closed_issue_another_open_pr_closes_is_not_reopened():
    old = taken(iss(765, state='CLOSED'), 790)
    v = judge(pr(n=789, closes=[old]), {(REPO, 765): old})
    assert v['kind'] == 'needs_input' and '#790' in v['why']


def test_of_two_closed_issues_the_branch_named_one_is_reopened():
    v = judge(pr(closes=[iss(700, state='CLOSED'), iss(765, state='CLOSED')], branch='fix-765'))
    assert v['kind'] == 'reopen' and v['new'] == 765
    v = judge(pr(closes=[iss(765, state='CLOSED'), iss(700, state='CLOSED')]))
    assert v['new'] == 700


class World407(World):
    """World with issue reopen, issue create and board add. on_read(n) runs before each issue read."""

    def __init__(self, p, issues=(), filed=None, fail_edit=0, no_card_on_add=False):
        super().__init__(p, issues)
        self.filed, self.fail_edit, self.no_card_on_add = filed, fail_edit, no_card_on_add
        self.added, self.on_read = [], None

    def gql(self, q, **v):
        if q is not O.PR_Q and self.on_read:
            self.on_read(v['n'])
        if q is O.PR_Q:  # a read is a snapshot: later edits do not show in it
            import copy
            return {'repository': {'pullRequest': copy.deepcopy(self.pr)}}
        return super().gql(q, **v)

    def sh(self, argv):
        if argv[:3] == ['gh', 'pr', 'edit'] and self.fail_edit:
            self.fail_edit -= 1
            raise RuntimeError('edit failed')
        if argv[:3] == ['gh', 'issue', 'reopen']:
            self.calls.append(argv)
            self.issues[int(argv[3])].update(state='OPEN', stateReason='REOPENED')
            return ''
        if argv[:3] == ['gh', 'issue', 'create']:
            k = 950 + len(self.created())
            self.calls.append(argv)
            self.issues[k] = iss(k, col=None)
            return f"https://github.com/{REPO}/issues/{k}\n"
        out = super().sh(argv)
        if argv[:3] == ['gh', 'pr', 'edit']:  # GitHub links the issues the new body closes
            import re
            ks = {int(k) for k in re.findall(r'(?im)^\s*(?:fixes|closes)\s+#(\d+)', self.pr['body'])}
            self.pr['closingIssuesReferences']['nodes'] = [self.issues[k] for k in sorted(ks) if k in self.issues]
        return out

    def add(self, k):
        self.added.append(k)
        if not self.no_card_on_add:
            self.issues[k]['projectItems'] = {'nodes': [{'id': f'ITEM{k}', 'project': {'id': B.id},
                                                         'fieldValueByName': None}]}

    def created(self):
        return [c for c in self.calls if c[:3] == ['gh', 'issue', 'create']]

    def fixer(self, dry=False):
        return O.Fixer({'gql': self.gql}, self.sh, dry=dry, move=self.move, make_draft=self.drafts.append,
                       add=self.add, filed=self.filed)


@pytest.fixture
def filed(tmp_path):
    return tmp_path / 'filed.json'


def test_the_fixer_reopens_a_closed_issue_and_moves_it_to_active(filed):
    """platform #789: Fixes #765, closed by hand; its card went to Done."""
    w = World407(pr(n=789, closes=[iss(765, col=board.DONE, state='CLOSED')], body='Fixes #765'),
                 [iss(765, col=board.DONE, state='CLOSED')], filed)
    v = w.fixer().check(789)
    assert v['kind'] == 'reopen' and not v['incomplete']
    assert ['gh', 'issue', 'reopen', '765', '-R', REPO] in w.calls
    assert w.moves == [(765, board.ACTIVE, 'issue')] and w.pr['body'] == 'Fixes #765'
    (c,) = w.comments()
    assert '<!-- swarm-one-active reopen 765 -->' in c[c.index('--body') + 1]


def test_the_fixer_links_reopens_and_adds_a_refs_issue_with_no_card(filed):
    """platform #835: "Refs #608", closed, and its card is gone."""
    w = World407(tpr(n=835, body='Refs #608'), [iss(608, col=None, state='CLOSED')], filed)
    v = w.fixer().check(835)
    assert v['kind'] == 'reopen' and 'Closes #608' in w.pr['body']
    assert w.added == [608] and w.moves == [(608, board.ACTIVE, 'issue')] and len(w.comments()) == 1


def test_the_fixer_links_a_refs_issue(filed):
    """platform #783: Refs #693, #743; #693 has its own PR."""
    w = World407(tpr(n=783, body='Refs #693, #743'), [taken(iss(693), 700), iss(743, col=board.BACKLOG)], filed)
    w.fixer().check(783)
    assert w.pr['body'].endswith('Closes #743\n') and w.moves == [(743, board.ACTIVE, 'issue')]


def test_the_fixer_files_an_issue_links_it_and_moves_it_to_active(filed):
    """platform #782: no closing link and no name: an issue is filed from the title."""
    w = World407(tpr('Show the queue age on the card', n=782), (), filed)
    v = w.fixer().check(782)
    assert v['kind'] == 'file' and v['new'] == 950 and not v['incomplete']
    (c,) = w.created()
    assert c[c.index('--title') + 1] == 'Show the queue age on the card'
    assert 'Closes #950' in w.pr['body'] and w.added == [950] and w.moves == [(950, board.ACTIVE, 'issue')]
    assert O.filed_issue(REPO, 782, filed) == 950 and len(w.comments()) == 1
    assert w.fixer().check(782)['kind'] == 'ok'   # the next pass finds one Active issue


def test_a_failed_edit_after_filing_files_no_second_issue(filed):
    """Class 3: the edit fails after the issue exists. No comment is posted, the next pass
    tries again and reuses the issue it filed."""
    w = World407(tpr('Show the queue age', n=782), (), filed, fail_edit=1)
    with pytest.raises(RuntimeError):
        w.fixer().check(782)
    assert w.comments() == [] and O.filed_issue(REPO, 782, filed) == 950
    v = w.fixer().check(782)
    assert v['kind'] == 'file' and v['new'] == 950 and len(w.created()) == 1
    assert 'Closes #950' in w.pr['body'] and len(w.comments()) == 1


def test_an_add_that_shows_no_card_yet_records_nothing_and_the_handoff_waits(filed):
    """Class 3: the new issue shows no card yet: no comment, 'incomplete', the next pass retries."""
    w = World407(tpr('Show the queue age', n=782), (), filed, no_card_on_add=True)
    v = w.fixer().check(782)
    assert v['incomplete'] and w.comments() == [] and w.moves == []
    w.no_card_on_add = False
    v = w.fixer().check(782)
    assert not v['incomplete'] and len(w.created()) == 1 and w.moves == [(950, board.ACTIVE, 'issue')]


def test_the_filed_record_is_keyed_by_repo(filed):
    """Class 4: PR #782 of platform and PR #782 of tangentswarm are not the same PR."""
    O.record_filed(REPO, 782, 950, filed)
    O.record_filed('tangentcode/tangentswarm', 782, 12, filed)
    assert O.filed_issue(REPO, 782, filed) == 950
    assert O.filed_issue('tangentcode/tangentswarm', 782, filed) == 12
    assert O.filed_issue('tangentcode/other', 782, filed) is None


def test_two_writers_of_the_filed_record_both_keep_their_entry(filed):
    """Class 2: a locked read-modify-write: no writer drops the other's entry."""
    ts = [threading.Thread(target=O.record_filed, args=(REPO, n, 900 + n, filed)) for n in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(5)
    assert all(O.filed_issue(REPO, n, filed) == 900 + n for n in range(20))


def test_an_issue_another_pr_took_meanwhile_is_not_moved(filed):
    """Class 1: #743 is free at the verdict; another PR closes it by the time of the move."""
    w = World407(tpr(n=783, body='Refs #743'), [iss(743, col=board.BACKLOG)], filed)
    reads = []

    def on_read(n):
        reads.append(n)
        if len(reads) == 2:  # the read right before the move
            taken(w.issues[743], 801)
    w.on_read = on_read
    v = w.fixer().check(783)
    assert v['incomplete'] and w.moves == [] and w.comments() == []


def test_an_issue_reopened_meanwhile_is_not_reopened_again(filed):
    """Class 1 and 5: someone reopened #765 after the verdict: no second reopen, it moves."""
    w = World407(pr(n=789, closes=[iss(765, col=board.DONE, state='CLOSED')]),
                 [iss(765, col=board.DONE, state='CLOSED')], filed)

    def on_read(n):
        if len([c for c in w.calls]) == 0 and w.issues[765]['state'] == 'CLOSED' and on_read.seen:
            w.issues[765]['state'] = 'OPEN'
        on_read.seen = True
    on_read.seen = False
    w.on_read = on_read
    v = w.fixer().check(789)
    assert not any(c[:3] == ['gh', 'issue', 'reopen'] for c in w.calls)
    assert w.moves == [(765, board.ACTIVE, 'issue')] and not v['incomplete']


def test_the_dry_run_files_and_reopens_nothing(filed):
    for p, issues in ((tpr('Some work', n=782), ()),
                      (pr(n=789, closes=[iss(765, col=board.DONE, state='CLOSED')]),
                       [iss(765, col=board.DONE, state='CLOSED')])):
        w = World407(p, issues, filed)
        v = w.fixer(dry=True).check(p['number'])
        assert w.calls == [] and w.moves == [] and w.added == [] and any('would' in d for d in v['did'])


def test_a_handoff_whose_fix_did_not_finish_does_not_reach_auto_review(hook_world, monkeypatch):
    """tangentswarm #407: the Refs issue was taken by another PR during the fix: no Active issue
    yet, so the PR does not move to Auto Review."""
    w = hook_world(tpr(body='Refs #743', draft=False), [iss(743, col=board.BACKLOG)])
    reads = []
    real = w.gql

    def gql(q, **v):
        if q is not O.PR_Q:
            reads.append(v['n'])
            if len(reads) == 2:
                taken(w.issues[743], 801)
        return real(q, **v)
    w.gql = gql
    ex = Hook(w)
    monkeypatch.setattr(ex, 'ask_codex', lambda *a, **k: None)
    ex.run(W.Action('handoff', 815, 'ready for review', {'head': 'a' * 40}))
    assert w.moves == []
    assert any('not moved to Auto Review' in d and 'did not finish' in d for d in ex.done)


def test_a_handoff_with_a_refs_issue_links_it_and_goes_to_auto_review(hook_world, monkeypatch):
    w = hook_world(tpr(body='Refs #743', draft=False), [iss(743, col=board.BACKLOG)])
    ex = Hook(w)
    monkeypatch.setattr(ex, 'ask_codex', lambda *a, **k: None)
    ex.run(W.Action('handoff', 815, 'ready for review', {'head': 'a' * 40}))
    assert w.moves == [(743, board.ACTIVE, 'issue'), (815, board.AUTO_REVIEW, 'pr')]
    assert 'Closes #743' in w.pr['body']


def test_an_open_closing_issue_with_no_card_is_added_not_sent_to_needs_input():
    """tangentswarm #407: it was Needs Input; now the issue goes on the board, in Active."""
    v = judge(pr(closes=[iss(950, col=None)]), {(REPO, 950): iss(950, col=None)})
    assert v['kind'] == 'fixes' and v['new'] == 950 and v['item'] is None
    v = judge(pr(closes=[iss(950, col=None)]), {(REPO, 950): taken(iss(950, col=None), 801)})
    assert v['kind'] == 'needs_input' and '#801' in v['why']


def test_a_refs_line_or_title_that_names_a_pull_request_is_not_an_issue(filed):
    """"Refs #700" where #700 is a pull request: read as no issue, so an issue is filed."""
    w = World407(tpr('Follow-up to #700', n=782, body='Refs #700'), (), filed)
    w.prs.add(700)
    assert O.read_issue(w.gql, REPO, 700) is None
    v = w.fixer().check(782)
    assert v['kind'] == 'file' and v['new'] == 950


def test_a_number_after_another_repos_name_is_not_this_repos_issue():
    """Class 4: the title of tangentswarm #422 says "(platform #782, #783)": #782 is platform's."""
    ts = 'tangentcode/tangentswarm'
    assert O.title_refs('Fix the flow (platform #782, #783 and #835)', ts) == []
    assert O.title_refs('Fix #12 (platform #782, #783)', ts) == [12]
    assert O.title_refs('Fix the flow (platform #782)', REPO) == [782]
    assert O.named_refs('Refs tangentswarm #12', REPO) == []


# -- Codex on PR #422 ---------------------------------------------------------------------------

def _fail_moves_once(w):
    real = w.move

    def move(*a):
        if not move.failed:
            move.failed = True
            raise RuntimeError('board write failed')
        real(*a)
    move.failed = False
    w.move = move


@pytest.mark.parametrize('case', ['reopen', 'file', 'refs-no-card'])
def test_a_failed_move_after_a_reopen_or_an_add_is_finished_next_pass(filed, case):
    """Class 3: the reopen or the board add worked, the move to Active failed. The issue is open
    with its card in Done or with no Status; the next pass moves it, it does not skip it."""
    if case == 'reopen':
        i = iss(765, col=board.DONE, state='CLOSED')  # one node: the PR's link shows the reopen
        p, issues = pr(n=789, closes=[i]), [i]
    elif case == 'file':
        p, issues = tpr('Show the queue age', n=782), ()
    else:
        p, issues = tpr(n=835, body='Refs #761'), [iss(761, col=None)]
    w = World407(p, issues, filed)
    _fail_moves_once(w)
    with pytest.raises(RuntimeError):
        w.fixer().check(p['number'])
    assert w.comments() == []
    v = w.fixer().check(p['number'])
    assert v['kind'] == 'fixes' and not v['incomplete'], v
    k = v['new']
    assert w.moves == [(k, board.ACTIVE, 'issue')] and len(w.comments()) == 1
    assert len([c for c in w.calls if c[:3] == ['gh', 'issue', 'reopen']]) <= 1 and len(w.created()) <= 1
    assert w.fixer().check(p['number'])['kind'] == 'ok'


@pytest.mark.parametrize('col', [board.DONE, board.CANCELED, 'no-status'])
def test_an_open_closing_issue_stranded_in_done_canceled_or_no_status_moves_to_active(col):
    i = iss(765, col=None if col == 'no-status' else col)
    if col == 'no-status':
        i['projectItems'] = {'nodes': [{'id': 'ITEM765', 'project': {'id': B.id}, 'fieldValueByName': None}]}
    v = judge(pr(closes=[i]), {(REPO, 765): i})
    assert v['kind'] == 'fixes' and v['new'] == 765 and v['item'] == 'ITEM765'


def test_an_issue_taken_meanwhile_loses_the_link_and_the_next_pass_is_not_ok(filed):
    """Class 1: #743 is free at the verdict and in Active; another PR closes it by the time of
    the move. The link this pass added is taken out, so the next pass does not see a PR that
    owns an issue another PR closes."""
    w = World407(tpr(n=783, body='Refs #743'), [iss(743)], filed)
    reads = []

    def on_read(n):
        reads.append(n)
        if len(reads) == 3:  # after the pre-link check, before the move
            taken(w.issues[743], 801)
    w.on_read = on_read
    v = w.fixer().check(783)
    assert v['incomplete'] and w.pr['body'] == 'Refs #743' and w.comments() == []
    w.on_read = None
    assert w.fixer().check(783)['kind'] != 'ok'


@pytest.mark.parametrize('kind', ['fixes', 'reopen'])
def test_an_issue_taken_before_the_link_gets_no_link_at_all(filed, kind):
    """Class 1: the ownership check runs on a fresh read before the body edit."""
    i = iss(743, col=board.BACKLOG) if kind == 'fixes' else iss(743, col=board.DONE, state='CLOSED')
    w = World407(tpr(n=783, body='Refs #743'), [i], filed)
    reads = []

    def on_read(n):
        reads.append(n)
        if len(reads) == 2:  # the read in claim, before the link
            taken(w.issues[743], 801)
    w.on_read = on_read
    v = w.fixer().check(783)
    assert v['kind'] == kind and v['incomplete']
    assert not any(c[:3] == ['gh', 'pr', 'edit'] for c in w.calls) and w.moves == []


def test_a_filed_issue_that_cannot_reach_active_is_unlinked_and_relinked_next_pass(filed):
    w = World407(tpr('Show the queue age', n=782), (), filed, no_card_on_add=True)
    v = w.fixer().check(782)
    assert v['incomplete'] and 'Closes #950' not in w.pr['body']
    w.no_card_on_add = False
    w.fixer().check(782)
    assert 'Closes #950' in w.pr['body'] and len(w.created()) == 1


def held(n, col=board.TRIAGE):
    return iss(n, col=col, labels=['human-review'])


@pytest.mark.parametrize('where', ['refs', 'title'])
def test_a_triage_held_refs_or_title_issue_goes_to_needs_input_not_a_filed_issue(where):
    """A human-review issue in Triage waits for Michal (tangentswarm #220): no second issue is filed."""
    p = tpr('Some work', body='Refs #743') if where == 'refs' else tpr('Some work (#743)')
    v = judge(p, {(REPO, 743): held(743)})
    assert v['kind'] == 'needs_input' and 'refused' in v['why'] and '#743' in v['why']


def test_a_work2_refs_issue_goes_to_needs_input_not_a_filed_issue():
    v = judge(tpr('Some work', body='Refs #743'), {(REPO, 743): iss(743, col=board.BACKLOG, labels=['work2'])})
    assert v['kind'] == 'needs_input' and 'work2' in v['why']


def test_a_triage_held_refs_issue_gives_way_to_a_free_one():
    v = judge(tpr(body='Refs #743, #744'), {(REPO, 743): held(743), (REPO, 744): iss(744, col=board.BACKLOG)})
    assert v['kind'] == 'fixes' and v['new'] == 744


def _taken_on_read(w, at, then=None):
    reads = []

    def on_read(n):
        reads.append(n)
        if len(reads) == at:
            taken(w.issues[n], 801)
            if then:
                then()
    w.on_read = on_read


def test_a_rollback_keeps_a_body_edit_made_after_the_link(filed):
    """Codex on PR #422: someone edits the body after the link; the issue is taken before the
    move. The rollback takes out only the added line; the other edit stays."""
    w = World407(tpr(n=783, body='Refs #743'), [iss(743, col=board.BACKLOG)], filed)
    _taken_on_read(w, 3, then=lambda: w.pr.update(body=w.pr['body'] + '\nA note Michal added.\n'))
    v = w.fixer().check(783)
    assert v['incomplete'] and w.moves == [] and w.comments() == []
    assert 'Closes #743' not in w.pr['body'] and 'A note Michal added.' in w.pr['body']
    assert w.pr['body'].startswith('Refs #743')


def test_the_link_keeps_a_body_edit_made_after_the_check_read_the_pr(filed):
    """Neighbor: the body changed between the check's PR read and the link edit. The link
    starts from the body read now, so the edit stays."""
    w = World407(tpr(n=783, body='Refs #743'), [iss(743, col=board.BACKLOG)], filed)
    reads = []

    def on_read(n):
        reads.append(n)
        if len(reads) == 2:  # the ownership read in claim, after the check read the PR
            w.pr['body'] = 'Refs #743\n\nA note Michal added.'
    w.on_read = on_read
    w.fixer().check(783)
    assert w.pr['body'] == 'Refs #743\n\nA note Michal added.\n\nCloses #743\n'
    assert w.moves == [(743, board.ACTIVE, 'issue')]


def test_a_rollback_writes_nothing_when_the_line_is_gone_already(filed):
    """Neighbor: someone took the added line out already: no second body write."""
    w = World407(tpr(n=783, body='Refs #743'), [iss(743, col=board.BACKLOG)], filed)
    _taken_on_read(w, 3, then=lambda: w.pr.update(body='Refs #743, reworded'))
    v = w.fixer().check(783)
    edits = [c for c in w.calls if c[:3] == ['gh', 'pr', 'edit']]
    assert v['incomplete'] and len(edits) == 1 and w.pr['body'] == 'Refs #743, reworded'


def test_a_rollback_in_the_middle_of_the_body_keeps_both_sides(filed):
    w = World407(tpr(n=783, body='Refs #743'), [iss(743, col=board.BACKLOG)], filed)
    _taken_on_read(w, 3, then=lambda: w.pr.update(body=w.pr['body'] + 'Tail line.\n'))
    w.fixer().check(783)
    assert w.pr['body'] == 'Refs #743\nTail line.\n'


# -- tangentswarm #884: the refile target is closed by another open PR ----------------------------

def _world884(filed, col=board.IN_PROGRESS, others=(1329,), draft=True, target_col=board.ACTIVE):
    """platform #1328 closes #456, closed as not planned with "Duplicate of #457" and taken off the
    board. #457 is open, and PR #1329 closes it."""
    old = iss(456, col=None, state='CLOSED', reason='NOT_PLANNED', events=[said('Duplicate of #457')])
    return World407(pr(n=1328, col=col, closes=[old], body='Fixes #456', draft=draft),
                    [old, taken(iss(457, col=target_col), *others)], filed)


def _body(c):
    return c[c.index('--body') + 1]


@pytest.mark.parametrize('target_col', [board.ACTIVE, board.BACKLOG])
def test_a_refile_target_another_open_pr_closes_goes_to_needs_input_with_the_reason(filed, target_col):
    w = _world884(filed, draft=False, target_col=target_col)
    v = w.fixer().check(1328)
    assert v['kind'] == 'needs_input' and not v['incomplete']
    assert w.moves == [(1328, board.NEEDS_INPUT, 'pr')] and w.drafts == [1328]
    (c,) = w.comments()
    assert '#1329' in _body(c) and 'If #456 is not a duplicate of #457, reopen it' in _body(c)
    assert '<!-- swarm-needs-input -->' in _body(c) and 'Add a "Fixes #N" line' not in _body(c)
    # the body is not edited, and the issue is not reopened: a person decides
    assert w.pr['body'] == 'Fixes #456' and w.issues[456]['state'] == 'CLOSED'
    # Class 5: a second pass or a duplicate event does nothing again
    assert w.fixer().check(1328)['done_before'] and len(w.comments()) == 1 and len(w.moves) == 1


@pytest.mark.parametrize('others,repo', [((), REPO), ((1328,), REPO), ((1329,), 'tangentcode/tangentswarm')])
def test_a_refile_target_no_other_pr_of_this_repo_closes_is_still_retargeted(filed, others, repo):
    """Free, closed by this PR itself, or closed by a PR of another repo with its own numbers (class 4)."""
    w = _world884(filed)
    taken(w.issues[457], *others, repo=repo)
    v = w.fixer().check(1328)
    assert v['kind'] == 'retarget' and not v['incomplete'] and 'Fixes #457' in w.pr['body']


def test_the_wrongly_closed_issue_goes_to_active_after_a_person_reopens_it(filed):
    """The way out that the comment names: #456 is reopened and has no card."""
    w = _world884(filed)
    w.fixer().check(1328)
    w.sh(['gh', 'issue', 'reopen', '456', '-R', REPO])
    v = w.fixer().check(1328)
    assert v['kind'] == 'fixes' and v['new'] == 456 and not v['incomplete']
    assert w.added == [456] and w.moves[-1] == (456, board.ACTIVE, 'issue')
    assert w.fixer().check(1328)['kind'] == 'ok'


def test_a_refile_target_taken_after_the_verdict_goes_to_needs_input_next_pass(filed):
    """Class 1: #457 is free at the verdict and taken in claim(): nothing is written. The next
    pass says why, it does not try the same retarget again."""
    w = _world884(filed, others=())
    reads = []

    def on_read(n):
        reads.append(n)
        if len(reads) == 2:  # the read in claim, before the link
            taken(w.issues[457], 1329)
    w.on_read = on_read
    v = w.fixer().check(1328)
    assert v['kind'] == 'retarget' and v['incomplete'] and w.calls == [] and w.moves == []
    v = w.fixer().check(1328)
    assert v['kind'] == 'needs_input' and w.moves == [(1328, board.NEEDS_INPUT, 'pr')] and len(w.comments()) == 1


def test_a_failed_comment_for_a_taken_refile_target_is_posted_next_pass(filed):
    """Class 3: the move worked and the comment failed: the next pass posts it, with no second move."""
    w = _world884(filed)
    real, failed = w.sh, []

    def sh(argv):
        if argv[:3] == ['gh', 'pr', 'comment'] and not failed:
            failed.append(1)
            raise RuntimeError('comment failed')
        return real(argv)
    w.sh = sh
    with pytest.raises(RuntimeError):
        w.fixer().check(1328)
    assert w.comments() == []
    w.fixer().check(1328)
    assert w.moves == [(1328, board.NEEDS_INPUT, 'pr')] and len(w.comments()) == 1
