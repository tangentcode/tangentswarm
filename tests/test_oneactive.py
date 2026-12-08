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


def test_a_closed_issue_with_no_refile_goes_to_needs_input():
    v = judge(pr(closes=[iss(765, state='CLOSED')]))
    assert v['kind'] == 'needs_input' and 'no refiled issue' in v['why']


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
        self.calls, self.moves, self.drafts = [], [], []

    def gql(self, q, **v):
        if q is O.PR_Q:
            return {'repository': {'pullRequest': self.pr}}
        return {'repository': {'issue': self.issues.get(v['n'])}}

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
    assert v['kind'] == 'retarget' and 'Fixes #900' in w.pr['body']
    assert w.moves == [] and w.comments() == []
    assert any('not moved to Active' in d for d in v['did'])
