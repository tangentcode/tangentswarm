"""Project 6 worker done: verify, merge and clean up on the server, no AI (tangentswarm #89).
Every GitHub, tmux and git call is a fake: no network in these tests."""
import json

import pytest

from tangentswarm import alerts, board, eventdb, p6cap, p6merge as M, webhook as W

HEAD = 'a' * 40
OLD = 'b' * 40
TS = 'tangentcode/tangentswarm'
METH = 'tangentcode/methodology'
CODEX = {'login': 'chatgpt-codex-connector'}
WORKER = {'login': 'tangentstorm'}
B6 = board.for_repo(TS)


def summary(head=HEAD, status='completed', anyf=False, unres=False):
    st = {'code_review': {'commit_sha': head, 'has_any_findings': anyf, 'has_unresolved_findings': unres,
                          'status': status}}
    return {'author': CODEX, 'body': f'<!-- codex-review-state:v1 {json.dumps(st)} -->\nCodex Review Summary'}


def check(name='tests', status='COMPLETED', conclusion='SUCCESS', required=True):
    return {'__typename': 'CheckRun', 'name': name, 'status': status, 'conclusion': conclusion, 'isRequired': required}


def thread(resolved=False, outdated=False, replies=(), opener=CODEX, oid=HEAD):
    cs = [{'author': opener, 'originalCommit': {'oid': oid}}] + [{'author': a, 'originalCommit': {'oid': oid}}
                                                                  for a in replies]
    return {'id': f'T{len(replies)}{int(resolved)}{int(outdated)}', 'isResolved': resolved, 'isOutdated': outdated,
            'comments': {'nodes': cs}}


def full(head=HEAD, state='OPEN', draft=False, base='main', mergeable='MERGEABLE', comments=None, threads=(),
         checks=None, closes=((89, 'OPEN', TS),), branch='p6-done-automerge', hrepo=TS):
    return {'number': 90, 'state': state, 'isDraft': draft, 'baseRefName': base, 'headRefOid': head,
            'headRefName': branch, 'headRepository': {'nameWithOwner': hrepo}, 'mergeable': mergeable,
            'closingIssuesReferences': {'nodes': [{'number': n, 'state': s, 'repository': {'nameWithOwner': r}}
                                                  for n, s, r in closes]},
            'comments': {'nodes': [summary(head)] if comments is None else comments},
            'reviews': {'nodes': []}, 'reviewThreads': {'nodes': list(threads)},
            'commits': {'nodes': [{'commit': {'oid': head, 'statusCheckRollup': {'contexts': {
                'nodes': [check()] if checks is None else checks}}}}]}}


class World:
    """The fakes of one run: GitHub (gql, gh), tmux, the worktree remover and MethBot."""

    def __init__(self, prs, windows=('@1\tswarm-90-done-automerge', '@2\tswarm-9-other', '@3\tswarm-900-x',
                                     '@4\tmeth-90-doc'), remove=None, live=None, backlog=None, inflight=(),
                 launch=None):
        self.prs = list(prs)  # one read each; the last one repeats
        self.gh, self.tmuxed, self.posts, self.wakes, self.slept, self.removed = [], [], [], [], [], []
        self.retried = []
        self.windows = windows
        self.merges_on_command = True
        self._remove = remove
        # tangentswarm #321: the cap is config (SWARM_P6_LIVE_TARGET). By default three slots are
        # free, one per backlog issue, whatever the cap is.
        self.live = p6cap.LIVE_TARGET - 3 if live is None else live
        self.inflight, self.launched, self._launch = set(inflight), [], launch
        self.backlog = backlog if backlog is not None else [
            {'repo': TS, 'number': 95}, {'repo': METH, 'number': 120}, {'repo': TS, 'number': 99}]
        self.card_reads = []  # (repo, n) of each card read
        self.resolves = []

    resolves = None  # tangentswarm #454: the thread ids of each resolve mutation
    resolve_fails = False
    resolve_ok = True
    cols = None  # tangentswarm #270: the card column of each fresh PR card read (the last one repeats)
    card_heads = None  # and the PR head of each one (default: the PR read's head)

    def gql(self, q, **v):
        if q is board.PR_CARD_Q:
            pr = self.prs[0]
            cols = self.cols or [board.IN_PROGRESS]
            col = cols.pop(0) if len(cols) > 1 else cols[0]
            heads = self.card_heads or [pr.get('headRefOid')]
            head = heads.pop(0) if len(heads) > 1 else heads[0]
            return {'repository': {'pullRequest': {'state': pr.get('state'), 'isDraft': pr.get('isDraft'),
                                                   'headRefOid': head, 'projectItems': {'nodes': [
                {'id': 'OTHER', 'project': {'id': 'P4'}},
                {'id': f"ITEM{v['n']}", 'project': {'id': B6.id},
                 'fieldValueByName': {'name': col, 'optionId': B6.option.get(col)}}]}}}}
        if 'issueOrPullRequest' in q:
            self.card_reads.append((f"{v['owner']}/{v['name']}", v['n']))
            return {'repository': {'issueOrPullRequest': {'projectItems': {'nodes': [
                {'id': f"ITEM{v['n']}", 'project': {'id': B6.id}}, {'id': 'OTHER', 'project': {'id': 'P4'}}]}}}}
        if 'resolveReviewThread' in q:  # tangentswarm #454
            self.resolves.append(v['id'])
            if self.resolve_fails:
                raise RuntimeError('resolve refused')
            for pr in self.prs:
                for t in pr['reviewThreads']['nodes']:
                    if t['id'] == v['id']:
                        t['isResolved'] = self.resolve_ok
            return {'resolveReviewThread': {'thread': {'id': v['id'], 'isResolved': self.resolve_ok}}}
        pr = self.prs.pop(0) if len(self.prs) > 1 else self.prs[0]
        return {'repository': {'p': pr}}

    def sh(self, argv):
        self.gh.append(argv)
        if argv[:3] == ['gh', 'pr', 'merge'] and self.merges_on_command:
            self.prs = [dict(self.prs[-1], state='MERGED')]
        return ''

    def cleanup(self, repo, n, branch, head, report=None):
        """The fake mergecleanup.after_merge (tangentswarm #118; tests/test_mergecleanup.py tests it)."""
        name = repo.split('/')[1]
        self.removed.append((name, branch, True))
        if self._remove:
            return self._remove(repo, branch, report)
        code = {TS: 'swarm', METH: 'meth'}[repo]
        return {'state': 'done', 'notes': [f'closed window {code}-{n}-x', f'removed worktree /ver/{name}.{branch}',
                                           f'deleted local branch {branch}']}

    def retry(self, repo, n):
        self.retried.append((repo, n))
        return None

    def kw(self, **extra):
        return {**dict(gql=self.gql, sh=self.sh, cleanup=self.cleanup, retry=self.retry,
                       live=lambda: self.live, backlog=lambda: self.backlog, sleep=self.slept.append,
                       launch=self.launch, inflight=lambda: self.inflight), **extra}

    def launch(self, i):
        self.launched.append(f"{i['repo']}#{i['number']}")
        if self._launch:
            self._launch(i)

    def run(self, repo=TS, n=90, head=HEAD, trigger='done', **extra):
        kw = self.kw(**extra)
        tell = lambda *a, **k: alerts.tell_methbot(*a, post=self.posts.append, **k)  # noqa: E731
        wake = lambda why, key, pr: self.wakes.append((why, key, pr)) or 'woke swarmbot'  # noqa: E731
        return M.run(repo, n, head, trigger, tell=tell, wake=wake, **kw)

    def merges(self):
        return [a for a in self.gh if a[:3] == ['gh', 'pr', 'merge']]

    def moves(self):
        return [a[a.index('--id') + 1] for a in self.gh if a[:3] == ['gh', 'project', 'item-edit']]


# -- the comment marker -----------------------------------------------------------------------

def test_merge_ready_sha_reads_only_a_first_line_with_the_full_sha():
    assert M.merge_ready_sha(f'MERGE-READY {HEAD}\nall green') == HEAD
    assert M.merge_ready_sha(f'\n  MERGE-READY {HEAD}') == HEAD
    assert M.merge_ready_sha('MERGE-READY abc1234') is None
    assert M.merge_ready_sha(f'Done.\nMERGE-READY {HEAD}') is None
    assert M.merge_ready_sha(f'MERGE-READY {HEAD}x') is None
    assert M.merge_ready_sha('') is None and M.merge_ready_sha(None) is None


# -- verify: every check on the exact head --------------------------------------------------

def test_a_clean_pr_has_no_problem():
    assert M.problems(full(), HEAD) == []


@pytest.mark.parametrize('pr, why', [
    (full(state='CLOSED'), 'the PR is closed'),
    (full(draft=True), 'the PR is a draft'),
    (full(base='work'), 'targets work, not main'),
    (full(head=OLD), f'the PR head is {OLD[:8]}, not the reported {HEAD[:8]}'),
    (full(comments=[summary(status='running', anyf=None, unres=None)]), 'Codex is not clean'),
    (full(comments=[summary(anyf=True, unres=True)]), 'Codex is not clean'),
    (full(comments=[summary(head=OLD)]), 'Codex is not clean'),
    (full(comments=[]), 'Codex is not clean'),
    (full(threads=[thread()]), 'Codex is not clean'),  # an open Codex thread on the head is a finding
    (full(threads=[thread(opener=WORKER)]), '1 unresolved review thread(s)'),
    (full(threads=[thread(outdated=True, oid=OLD)]), '1 unresolved review thread(s)'),
    (full(threads=[thread(outdated=True, oid=OLD, replies=[CODEX])]), '1 unresolved review thread(s)'),
    (full(checks=[check(conclusion='FAILURE')]), 'required CI is not green: "tests" failure'),
    (full(checks=[check(status='IN_PROGRESS', conclusion=None)]), 'required CI is still running: "tests"'),
    (full(checks=[{'__typename': 'StatusContext', 'context': 'ci/x', 'state': 'ERROR', 'isRequired': True}]),
     'required CI is not green: "ci/x" error'),
    (full(checks=[{'__typename': 'StatusContext', 'context': 'ci/x', 'state': 'PENDING', 'isRequired': True}]),
     'required CI is still running: "ci/x"'),
    (full(mergeable='CONFLICTING'), 'the PR conflicts with main'),
    (full(mergeable='UNKNOWN'), 'GitHub has not confirmed the PR merges cleanly (mergeable UNKNOWN)'),
    ({}, 'the PR could not be read'),
])
def test_each_failed_check_is_a_reason(pr, why):
    out = M.problems(pr, HEAD)
    assert any(why in r for r in out), out


def test_a_codex_clean_receipt_without_the_completed_summary_is_not_clean():
    receipt = {'author': CODEX, 'body': f"Codex Review: Didn't find any major issues.\nReviewed commit: {HEAD[:10]}"}
    assert 'no completed review-state summary' in M.problems(full(comments=[receipt]), HEAD)[0]


def test_the_env_notice_with_a_clean_receipt_passes_the_merge_check():
    """tangentswarm #160, the shape of #159 at 5fcc1eaa: the only Codex review comment on the
    head is the "create an environment" notice (a reply in a resolved thread), with a clean
    receipt and a clean summary. It passes; a real finding next to it still blocks."""
    notice = ('To use Codex here, [create an environment for this repo]'
              '(https://chatgpt.com/codex/cloud/settings/environments).')
    receipt = {'author': CODEX, 'body': f"Codex Review: Didn't find any major issues.\nReviewed commit: {HEAD[:10]}"}

    def review(*bodies):
        return {'author': CODEX, 'commit': {'oid': HEAD},
                'comments': {'totalCount': len(bodies), 'nodes': [{'body': b} for b in bodies]}}
    pr = full(comments=[summary(), receipt], threads=[thread(resolved=True, replies=[CODEX])])
    pr['reviews']['nodes'] = [review(notice)]
    assert M.problems(pr, HEAD) == []
    pr['reviews']['nodes'] = [review(notice, 'P1: a real bug')]
    assert 'a Codex review of' in M.problems(pr, HEAD)[0]


def test_the_merge_read_asks_for_the_review_comment_bodies():
    assert 'comments(first:20){totalCount nodes{body}}' in M.FIELDS


def test_ok_threads_and_checks_do_not_block():
    pr = full(threads=[thread(resolved=True), thread(outdated=True, oid=OLD, replies=[WORKER])],
              checks=[check(), check('lint', conclusion='SKIPPED'), check('docs', conclusion='FAILURE', required=False),
                      {'__typename': 'StatusContext', 'context': 'ci/x', 'state': 'SUCCESS', 'isRequired': True}])
    assert M.problems(pr, HEAD) == []


def test_no_required_check_passes():
    assert M.problems(full(checks=[]), HEAD) == []


def test_every_failed_check_is_listed():
    out = M.problems(full(draft=True, mergeable='CONFLICTING', checks=[check(conclusion='FAILURE')]), HEAD)
    assert len(out) == 3


# -- all checks pass: merge and clean up ---------------------------------------------------

def test_a_clean_done_merges_at_the_head_and_cleans_up():
    w = World([full()])
    r = w.run()
    assert r['merged'] is True and r['pr'] == 90
    assert w.merges() == [['gh', 'pr', 'merge', '90', '-R', TS, '--merge', '--match-head-commit', HEAD]]
    assert w.moves() == ['ITEM90', 'ITEM89']  # the PR card and the closed issue card, Project 6 only
    assert all(a[a.index('--project-id') + 1] == B6.id and a[-1] == B6.option[board.DONE]
               for a in w.gh if a[:3] == ['gh', 'project', 'item-edit'])
    assert ['gh', 'issue', 'close', '89', '-R', TS, '--reason', 'completed'] in w.gh
    assert 'closed window swarm-90-x' in r['notes']
    assert w.removed == [('tangentswarm', 'p6-done-automerge', True)]
    assert any('deleted local branch p6-done-automerge' in x for x in r['notes'])
    rows = eventdb.store().rows("source='p6merge'")
    assert [x['action'] for x in rows] == ['merged'] and rows[0]['repo'] == TS
    assert w.wakes == []  # tangentswarm #113: no deploy note; swarm-webhook starts the deploy itself
    assert w.launched == [f'{TS}#95', f'{METH}#120', f'{TS}#99']  # tangentswarm #98: launches, no MethBot pull
    assert any(f'queued launches of {TS}#95, {METH}#120, {TS}#99' in x for x in r['notes'])
    assert w.posts == []  # no exception: everything passed, and no 'pull' POST


def test_the_same_head_is_merged_once():
    w = World([full()])
    assert w.run()['merged'] is True
    again = w.run(trigger='comment')
    assert again['merged'] is True and again['already'] is True
    assert len(w.merges()) == 1 and len(w.launched) == 3  # the pull runs once per merge


def test_an_unknown_mergeable_is_read_again_before_it_fails():
    w = World([full(mergeable='UNKNOWN'), full()])
    assert w.run()['merged'] is True
    assert w.slept[:1] == [M.MERGEABLE_WAIT]
    w = World([full(mergeable='UNKNOWN')])
    r = w.run(n=91)
    assert r['merged'] is False and 'mergeable UNKNOWN' in r['why'] and len(w.slept) == M.MERGEABLE_TRIES - 1


def test_methodology_uses_meth_windows_and_no_deploy_note():
    w = World([full(closes=((7, 'CLOSED', METH),), hrepo=METH)])
    r = w.run(repo=METH)
    assert r['merged'] is True and 'closed window meth-90-x' in r['notes']
    assert w.wakes == [] and w.removed == [('methodology', 'p6-done-automerge', True)]
    assert not any(a[:3] == ['gh', 'issue', 'close'] for a in w.gh)  # already closed by the merge
    assert w.moves() == ['ITEM90', 'ITEM7']


def test_an_issue_of_a_repo_not_on_project_6_is_never_closed_or_moved():
    w = World([full(closes=((89, 'OPEN', 'tangentcode/platform'),))])
    r = w.run()
    assert r['merged'] is True
    assert w.moves() == ['ITEM90'] and not any(a[:3] == ['gh', 'issue', 'close'] for a in w.gh)
    assert any('tangentcode/platform#89: not a Project 6 issue' in x for x in r['notes'])


@pytest.mark.parametrize('state', ['OPEN', 'CLOSED'])
def test_a_cross_repo_issue_of_project_6_leaves_active_on_the_merge(state):
    """tangentswarm #114: methodology #111 "Fixes tangentcode/tangentswarm#107" merged, and #107
    stayed open in Active. Its card goes to Done and it is closed in its own repo."""
    w = World([full(closes=((107, state, TS),), hrepo=METH)])
    r = w.run(repo=METH)
    assert r['merged'] is True
    assert w.moves() == ['ITEM90', 'ITEM107']
    assert (METH, 90) in w.card_reads and (TS, 107) in w.card_reads and (METH, 107) not in w.card_reads
    closes = [a for a in w.gh if a[:3] == ['gh', 'issue', 'close']]
    assert closes == ([['gh', 'issue', 'close', '107', '-R', TS, '--reason', 'completed']] if state == 'OPEN' else [])
    assert f'issue {TS}#107 card -> Done' in r['notes']


def test_a_pr_merged_elsewhere_at_the_head_is_cleaned_up_with_no_merge():
    w = World([full(state='MERGED')])
    r = w.run(trigger='comment')
    assert r['merged'] is True and w.merges() == []
    assert any('already merged' in x for x in r['notes']) and w.removed


# -- any check fails: no merge, one MethBot exception per PR and head -----------------------

def test_a_failed_check_posts_one_exception_per_pr_and_head_and_never_merges():
    red = [check(conclusion='FAILURE')]  # tangentswarm #270: a draft alone only waits; red CI does not
    w = World([full(draft=True, checks=red)])
    r = w.run()
    assert r['merged'] is False and 'the PR is a draft' in r['why'] and r['methbot'] is True
    assert w.merges() == [] and w.tmuxed == [] and w.removed == [] and w.wakes == []
    assert len(w.posts) == 1 and w.posts[0]['kind'] == 'exception' and w.posts[0]['head'] == HEAD
    assert w.posts[0]['repo'] == TS and w.posts[0]['pr'] == 90 and 'the PR is a draft' in w.posts[0]['reason']
    again = w.run(trigger='comment')
    assert again['merged'] is False and len(w.posts) == 1  # deduped per PR and head
    w.prs = [full(head=OLD, draft=True, checks=red)]
    assert w.run(head=OLD)['merged'] is False and len(w.posts) == 2  # a new head is a new exception
    assert [x['action'] for x in eventdb.store().rows("source='p6merge'")] == ['refused'] * 3


def test_a_failed_merge_command_is_an_exception():
    w = World([full()])

    def sh(argv):
        w.gh.append(argv)
        if argv[:3] == ['gh', 'pr', 'merge']:
            raise RuntimeError('Head branch was modified')
    w.sh = sh
    r = w.run()
    assert r['merged'] is False and 'gh pr merge failed' in r['why']
    assert w.posts[0]['kind'] == 'exception' and w.tmuxed == []


def test_not_a_project_6_repo_or_not_a_full_sha_does_nothing():
    w = World([full()])
    assert 'not on a board that runs the swarm flow' in w.run(repo='tangentcode/platform')['why']
    assert 'full head sha' in w.run(head='abc')['why']
    assert w.gh == [] and w.posts == []


# -- cleanup problems after the merge are reported; the other steps go on --------------------

def left(state, text):
    """A fake cleanup that leaves the worktree: it reports text (once) unless state is busy."""
    def fake(repo, branch, report):
        if report and state != 'busy':
            report(repo, 90, HEAD, text, state)
        return {'state': state, 'notes': [text]}
    return fake


def test_a_dirty_worktree_is_left_and_reported_and_the_rest_goes_on():
    w = World([full()], remove=left('dirty', '/ver/tangentswarm.x has uncommitted or untracked changes'))
    r = w.run()
    assert r['merged'] is True and any('uncommitted' in x for x in r['notes'])
    kinds = [p['kind'] for p in w.posts]
    assert kinds == ['exception'] and 'uncommitted' in w.posts[0]['reason']
    assert w.launched  # the Backlog pull still went
    w.prs = [full()]
    w.run()  # the same head again: already merged, no second exception
    assert len(w.posts) == 1 and w.retried == [(TS, 90)]


def test_a_kept_branch_is_reported():
    w = World([full()], remove=left('kept', 'its tip cccccccc has commits that are not in the PR head'))
    w.run()
    assert [p['kind'] for p in w.posts] == ['exception'] and 'not in the PR head' in w.posts[0]['reason']


def test_a_busy_worker_is_no_exception_and_is_retried_on_the_next_report():
    """tangentswarm #118: the done report runs while the worker's own Claude is in its handoff
    call. It is busy: nothing is killed, no exception, and the cleanup stays pending."""
    w = World([full()], remove=left('busy', 'a Claude is busy in /ver/tangentswarm.x: retry later'))
    r = w.run()
    assert r['merged'] is True and w.posts == []
    assert any('the cleanup is pending' in x for x in r['notes'])
    w.run(trigger='merged')  # the merge event of the same head: the pending cleanup again
    assert w.retried == [(TS, 90)] and len(w.removed) == 1


# -- the Project 6 Backlog pull ---------------------------------------------------------------

def test_the_pull_takes_only_the_free_slots_in_order():
    w = World([full()], live=p6cap.LIVE_TARGET - 2)  # two free slots, whatever the cap is (#321)
    w.run()
    assert w.launched == [f'{TS}#95', f'{METH}#120'] and w.posts == []


def test_queued_launches_count_and_are_not_queued_twice():
    cap = p6cap.LIVE_TARGET  # tangentswarm #321: counts are in terms of the configured cap
    w = World([full()], live=cap - 3, inflight={(TS, 95)})  # #95 still in the spool
    r = w.run()
    assert w.launched == [f'{METH}#120', f'{TS}#99'] and w.posts == []  # cap - (cap-3) - 1 = 2 free, #95 skipped
    w = World([full()], live=cap - 2, inflight={(TS, 95), (METH, 120)})
    r = w.run(n=91)
    assert w.launched == [] and any('2 queued launches' in x and 'none pulled' in x for x in r['notes'])


def test_a_pick_that_cannot_be_queued_is_an_exception_and_the_rest_still_go():
    def launch(i):
        if i['number'] == 120:
            raise OSError('disk full')
    w = World([full()], launch=launch)
    r = w.run()
    assert w.launched == [f'{TS}#95', f'{METH}#120', f'{TS}#99']
    assert any(f'queued launches of {TS}#95, {TS}#99' in x for x in r['notes'])
    assert [p['kind'] for p in w.posts] == ['exception'] and f'{METH}#120 (OSError: disk full)' in w.posts[0]['reason']


def test_no_free_slot_or_an_empty_backlog_posts_no_pull():
    w = World([full()], live=p6cap.LIVE_TARGET)
    r = w.run()
    assert w.posts == [] and w.launched == [] and any('none pulled' in x for x in r['notes'])
    w = World([full()], backlog=[])
    r = w.run(n=91)
    assert w.posts == [] and w.launched == [] and any('no Project 6 Backlog issue' in x for x in r['notes'])


def item(n, col, repo=TS, labels=(), due=None, state='OPEN', kind='Issue'):
    return {'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': B6.option[col]},
            'content': {'__typename': kind, 'number': n, 'state': state, 'title': f't{n}',
                        'repository': {'nameWithOwner': repo},
                        'milestone': {'title': 'M', 'dueOn': due} if due else None,
                        'labels': {'nodes': [{'name': l} for l in labels]}}}


def test_backlog_issues_are_in_the_strict_order_and_triage_stays():
    pages = [
        [item(30, board.BACKLOG), item(40, board.BACKLOG, labels=['fast-track']), item(5, board.TRIAGE),
         item(12, board.BACKLOG, repo=METH, due='2026-12-01T00:00:00Z')],
        [item(8, board.BACKLOG, labels=['fast-track'], repo=METH), item(2, board.BACKLOG, state='CLOSED'),
         item(3, board.BACKLOG, repo='tangentcode/platform'), item(4, board.IN_PROGRESS),
         item(6, board.BACKLOG, kind='PullRequest'), item(20, board.BACKLOG, due='2026-11-20T00:00:00Z')],
    ]
    calls = []

    def gql(q, **v):
        calls.append(v['c'])
        i = len(calls) - 1
        return {'organization': {'projectV2': {'items': {'nodes': pages[i], 'pageInfo': {
            'hasNextPage': i == 0, 'endCursor': 'C1'}}}}}
    got = M.backlog_issues(gql, B6)
    assert [(i['repo'], i['number']) for i in got] == [(METH, 8), (TS, 40), (TS, 20), (METH, 12), (TS, 30)]
    assert calls == [None, 'C1']


@pytest.mark.usefixtures('swarm_made_trees')
def test_live_workers_counts_project_6_worktrees_with_a_claude(tmp_path):
    root = tmp_path
    panes = [(str(root / 'tangentswarm.a'), 'claude'), (str(root / 'tangentswarm.a' / 'tests'), 'node'),
             (str(root / 'methodology.b'), 'node'), (str(root / 'tangentswarm.c'), 'bash'),
             (str(root / 'platform.d'), 'claude'), (str(root / 'tangentswarm'), 'claude'),
             (str(root / 'x' / 'tangentswarm.e'), 'claude')]
    assert M.live_workers(panes=panes, root=root) == 2
    # tangentswarm #118: a merged PR's worker that is still ending holds no Backlog slot
    assert M.live_workers(panes=panes, root=root, exclude={'tangentswarm.a'}) == 1


def test_the_merged_pr_and_pending_cleanups_do_not_count_as_live_workers():
    from tangentswarm import mergecleanup
    with mergecleanup.update() as st:
        st[mergecleanup.key(METH, 70)] = dict(repo=METH, pr=70, branch='docs/busy')
        st[mergecleanup.key('tangentcode/platform', 5)] = dict(repo='tangentcode/platform', pr=5, branch='ptw-x')
    run = M.P6Merge(TS, 90, HEAD, 'done')
    assert run.finished({'headRefName': 'p6-done-automerge'}) == {'tangentswarm.p6-done-automerge',
                                                                  'methodology.docs-busy'}


# -- the MERGE-READY comment fallback in swarm-webhook ----------------------------------------

def comment(repo, body, user=WORKER, n=90, is_pr=True):
    issue = {'number': n, 'pull_request': {}} if is_pr else {'number': n}
    return {'action': 'created', 'repository': {'full_name': repo}, 'issue': issue,
            'comment': {'user': user, 'body': body, 'html_url': 'u'}}


@pytest.mark.parametrize('repo', [TS, METH])
def test_a_merge_ready_comment_on_a_project_6_pr_is_a_p6merge(repo):
    acts = W.classify('issue_comment', comment(repo, f'MERGE-READY {HEAD}\nAll green.'))
    assert [(a.kind, a.pr, a.args['head'], a.args['repo']) for a in acts] == [('p6merge', 90, HEAD, repo)]


@pytest.mark.parametrize('payload', [
    comment('tangentcode/platform', f'MERGE-READY {HEAD}'),
    comment(TS, f'MERGE-READY {HEAD}', user={'login': 'someone'}),
    comment(TS, 'MERGE-READY abc1234'),
    comment(TS, f'Ok.\nMERGE-READY {HEAD}'),
    comment(TS, f'MERGE-READY {HEAD}', is_pr=False),
])
def test_other_comments_are_not_a_p6merge(payload):
    assert 'p6merge' not in [a.kind for a in W.classify('issue_comment', payload)]


def test_the_executor_runs_the_merge_for_the_comment():
    ran = []
    ex = W.Executor(g={'gql': 'GQL'}, sh=lambda argv: '', wake_post=lambda p: None,
                    p6merge=lambda *a, **k: ran.append((a, k)) or {'merged': True, 'notes': ['card -> Done']})
    for a in W.classify('issue_comment', comment(TS, f'MERGE-READY {HEAD}')):
        ex.run(a)
    assert ran[0][0] == (TS, 90, HEAD, 'comment') and ran[0][1]['gql'] == 'GQL'
    assert ex.done == [f'{TS}#90 merged at {HEAD[:8]}; card -> Done'] and ex.errors == []
    ex = W.Executor(g={'gql': 'GQL'}, sh=lambda argv: '', p6merge=lambda *a, **k: {'merged': False, 'why': 'draft'})
    ex.run(W.classify('issue_comment', comment(TS, f'MERGE-READY {HEAD}'))[0])
    assert ex.done == [f'{TS}#90 not merged at {HEAD[:8]}: draft']
    ex = W.Executor(g={'gql': 'GQL'}, dry=True, p6merge=lambda *a, **k: pytest.fail('dry'))
    ex.run(W.classify('issue_comment', comment(TS, f'MERGE-READY {HEAD}'))[0])
    assert ex.done == [f'would verify and merge {TS}#90 at {HEAD[:8]}']


# -- Codex on PR #90: a MethBot POST that fails after the merge is sent again ---------------

def flaky(w, fail_kinds):
    """A MethBot POST that fails for these kinds until fail_kinds is emptied."""
    def tell(*a, **k):
        if a[0] in fail_kinds:
            return alerts.tell_methbot(*a, post=lambda p: False, **k)
        return alerts.tell_methbot(*a, post=w.posts.append, **k)
    return tell


def run_with(w, tell, **extra):
    kw = w.kw(**extra)
    return M.run(TS, 90, HEAD, 'done', tell=tell, wake=lambda why, key, pr: 'woke', **kw)


def _no_spool(i):
    raise OSError('spool is full')


@pytest.mark.parametrize('remove, launch, kinds', [
    (None, _no_spool, ['exception']),  # a pick that could not be queued
    (left('dirty', 'REFUSING: dirty'), None, ['exception']),
])
def test_a_failed_post_after_the_merge_is_sent_on_the_next_report_with_no_new_merge(remove, launch, kinds):
    w = World([full()], remove=remove, launch=launch)
    fail = set(kinds)
    r = run_with(w, flaky(w, fail))
    assert r['merged'] is True and w.posts == [] and len(w.merges()) == 1
    assert any('not sent' in x for x in r['notes'])
    again = run_with(w, flaky(w, fail))  # MethBot still down: kept again
    assert again['already'] is True and len(again['undelivered']) == len(kinds) and w.posts == []
    fail.clear()
    again = run_with(w, flaky(w, fail))  # MethBot is back: each pending POST goes once
    assert again['already'] is True and again['undelivered'] == []
    assert sorted(p['kind'] for p in w.posts) == sorted(kinds) and len(w.merges()) == 1
    run_with(w, flaky(w, fail))
    assert len(w.posts) == len(kinds)  # nothing is sent twice
    assert len(w.removed) == 1  # the cleanup itself never runs again


def test_a_delivered_post_leaves_no_pending_file():
    w = World([full()])
    w.run()
    p = M.P6Merge(TS, 90, HEAD, 'done').pending_path()
    assert not p.exists() and w.posts == []


# -- Codex on PR #90 (cfd3e08): a part read or a merge into another base never counts ---------

def test_more_than_100_threads_or_checks_is_a_reason():
    pr = full()
    pr['reviewThreads']['pageInfo'] = {'hasPreviousPage': True}
    assert M.problems(pr, HEAD) == [f"{M.THREADS_CUT}: the read has an earlier page that was not read"]
    pr = full()
    pr['commits']['nodes'][0]['commit']['statusCheckRollup']['contexts']['pageInfo'] = {'hasNextPage': True}
    assert M.problems(pr, HEAD) == ['more than 100 CI checks on the head: the required ones cannot all be read']


def test_a_codex_summary_out_of_the_read_is_not_clean():
    other = [{'author': WORKER, 'body': 'note'}] * 60  # the summary is older than the last 60 comments
    assert any('Codex is not clean' in r for r in M.problems(full(comments=other), HEAD))


def test_a_pr_merged_into_another_base_gets_no_cleanup():
    w = World([full(state='MERGED', base='work')])
    r = w.run(trigger='comment')
    assert r['merged'] is False and 'targets work, not main' in r['why']
    assert w.merges() == [] and w.moves() == [] and w.tmuxed == [] and w.removed == []
    assert not any(a[:3] == ['gh', 'issue', 'close'] for a in w.gh)
    assert [p['kind'] for p in w.posts] == ['exception']


# -- Codex on PR #90 (869bbe0): a merge queue only queues; no cleanup until it merged ---------

def test_a_queued_merge_is_not_done_and_gets_no_cleanup():
    w = World([full()])
    w.merges_on_command = False  # the command queued it; GitHub still shows it OPEN
    r = w.run()
    assert r['merged'] is False and 'does not show the PR merged' in r['why'] and 'it is open at' in r['why']
    assert len(w.merges()) == 1 and w.moves() == [] and w.tmuxed == [] and w.removed == []
    assert [p['kind'] for p in w.posts] == ['exception']
    assert len(w.slept) == M.MERGEABLE_TRIES - 1
    w.prs = [full(state='MERGED')]  # the queue merged it: the next report cleans up, with no new merge
    r = w.run(trigger='comment')
    assert r['merged'] is True and len(w.merges()) == 1 and w.removed


def test_a_merge_confirmed_on_a_later_read_goes_on():
    w = World([full()])
    w.merges_on_command = False
    real = w.sh

    def sh(argv):
        real(argv)
        if argv[:3] == ['gh', 'pr', 'merge']:
            w.prs = [full(), full(state='MERGED')]  # one more read still OPEN, then MERGED
    w.sh = sh
    assert w.run()['merged'] is True and w.slept == [M.MERGEABLE_WAIT] and w.removed


# -- Codex on PR #90 (2e61599): the merge event finishes a deferred Project 6 cleanup ---------

def merged_event(repo, head=HEAD):
    return {'action': 'closed', 'repository': {'full_name': repo},
            'pull_request': {'number': 90, 'merged': True, 'base': {'ref': 'main'},
                             'head': {'sha': head, 'ref': 'p6-done-automerge', 'repo': {'full_name': repo}}}}


class MergedEx(W.Executor):
    def card(self, n):
        return None, None

    def closing_issues(self, n):
        return []


@pytest.mark.parametrize('repo', [TS, METH])
def test_a_project_6_merge_event_runs_the_cleanup(repo):
    ran = []
    # tangentswarm #787: the merge reads the PR for its Done labels; an empty answer: none
    ex = MergedEx(g={'gql': lambda q, **v: {}}, sh=lambda argv: '', enqueue=lambda argv, by='': None,
                  p6merge=lambda *a, **k: ran.append(a) or {'merged': True, 'notes': ['closed window swarm-90-x']})
    acts = W.classify('pull_request', merged_event(repo))
    # tangentswarm #113: a tangentswarm merge also starts the deploy
    assert [a.kind for a in acts] == ['merged', 'p6cleanup'] + (['deploy'] if repo == TS else [])
    for a in acts:
        ex.run(a)
    assert ran == [(repo, 90, HEAD, 'merged')] and ex.errors == []
    assert f'{repo}#90 Project 6 cleanup at {HEAD[:8]}: closed window swarm-90-x' in ex.done


def test_a_platform_merge_event_never_runs_the_project_6_cleanup():
    cleaned = []
    ex = MergedEx(g={'gql': 'GQL'}, sh=lambda argv: '', enqueue=lambda argv, by='': None,
                  cascade=lambda: 'queued', signal_promoted=lambda: 'woken',
                  p6merge=lambda *a, **k: pytest.fail('platform'),
                  merge_cleanup=lambda *a: cleaned.append(a) or {'state': 'done', 'notes': ['removed worktree w']})
    acts = W.classify('pull_request', merged_event('tangentcode/platform'))
    assert [a.kind for a in acts] == ['merged', 'cleanup']  # tangentswarm #118: the platform cleanup
    for a in acts:
        ex.run(a)
    assert cleaned == [('tangentcode/platform', 90, 'p6-done-automerge', HEAD)]
    assert 'tangentcode/platform#90 merge cleanup: done: removed worktree w' in ex.done
    assert 'p6cleanup' not in [a.kind for a in W.classify('pull_request', merged_event(TS, head='abc'))]


def test_the_merge_event_after_a_queued_merge_cleans_up_with_no_second_merge():
    w = World([full()])
    w.merges_on_command = False
    assert w.run()['merged'] is False  # queued: no cleanup
    w.prs = [full(state='MERGED')]
    r = w.run(trigger='merged')  # the merge event
    assert r['merged'] is True and len(w.merges()) == 1 and w.removed and w.moves()
    again = w.run(trigger='merged')
    assert again['already'] is True and len(w.removed) == 1


# -- Codex on PR #90 (6a0f2c6): only the worker's own reply clears an outdated thread ----------

def test_replies_by_other_reviewers_do_not_clear_an_outdated_thread():
    alice, bob = {'login': 'alice'}, {'login': 'bob'}
    t = thread(outdated=True, oid=OLD, opener=alice, replies=[bob])
    assert M.unresolved_threads(full(threads=[t])) == [t['id']]
    t = thread(outdated=True, oid=OLD, opener=alice, replies=[bob, WORKER])
    assert M.unresolved_threads(full(threads=[t])) == []
    t = thread(outdated=False, opener=alice, replies=[WORKER])  # not outdated: a reply never clears it
    assert M.unresolved_threads(full(threads=[t])) == [t['id']]


def test_the_worker_login_is_the_webhook_identity():
    assert M.WORKER_LOGIN == W.MICHAL


# -- Codex on PR #90 (561c3f2): never a fork's or a diverged local worktree --------------------

@pytest.mark.parametrize('hrepo', ['someone/tangentswarm', None])
def test_a_fork_head_touches_no_local_worktree_or_branch(hrepo):
    w = World([full(hrepo=hrepo)])
    r = w.run()
    assert r['merged'] is True and w.removed == []
    assert any('no local worktree or branch is touched' in x for x in r['notes'])
    assert w.posts == []  # a note, not a problem


# -- Codex on PR #90 (362c4a7): a failed board step of the merge event never stops the cleanup --

@pytest.mark.parametrize('broken', ['card', 'closing_issues', 'cascade'])
def test_a_failed_merged_step_does_not_stop_the_project_6_cleanup(broken):
    ran = []

    class Broken(MergedEx):
        pass
    setattr(Broken, broken, lambda self, *a, **k: (_ for _ in ()).throw(RuntimeError(f'{broken} down')))
    ex = Broken(g={'gql': 'GQL'}, sh=lambda argv: '', enqueue=lambda argv, by='': None, wake_post=lambda p: None,
                p6merge=lambda *a, **k: ran.append(a) or {'merged': True, 'notes': []})
    for a in W.classify('pull_request', merged_event(TS)):
        ex.run(a)
    assert any(e.startswith('merged #90') and f'{broken} down' in e for e in ex.errors)
    assert ran == [(TS, 90, HEAD, 'merged')]


# -- tangentswarm #243: a board-flow change needs a state-matrix test ---------------------------

def with_files(pr, *paths, total=None):
    pr['files'] = {'totalCount': len(paths) if total is None else total, 'nodes': [{'path': p} for p in paths]}
    return pr


def test_the_changed_files_are_read_with_the_head():
    q = []
    M.read(lambda x: q.append(x) or {}, TS, 90)
    assert 'files(first:100){totalCount nodes{path}}' in q[0] and 'headRefOid' in q[0]  # one read


@pytest.mark.parametrize('paths, total, refused', [
    (('tangentswarm/fill.py',), None, True),
    (('tangentswarm/fill.py', 'tests/test_fill.py'), None, True),
    (('tangentswarm/fill.py', 'tests/test_fill_matrix.py'), None, False),
    (('README.md',), None, False),
    (('README.md',), 150, True),                       # cut off with no matrix test: fails closed
    (('README.md', 'tests/test_fill_matrix.py'), 150, False),
])
def test_a_board_flow_pr_without_a_matrix_test_may_not_merge(paths, total, refused):
    out = M.problems(with_files(full(), *paths, total=total), HEAD, repo=TS)
    assert bool(out) is refused
    assert all('#243' in x for x in out)


def test_the_matrix_rule_is_for_tangentswarm_only():
    # the same path in another repo is not the tangentswarm module
    assert M.problems(with_files(full(), 'tangentswarm/fill.py'), HEAD, repo=METH) == []
    assert M.problems(with_files(full(), 'tangentswarm/fill.py'), HEAD, repo=TS) != []


def test_a_pr_with_no_files_field_is_not_refused_by_the_matrix_rule():
    assert M.problems(full(), HEAD, repo=TS) == []


def test_a_board_flow_pr_without_a_matrix_test_is_refused_and_never_merged():
    w = World([with_files(full(), 'tangentswarm/fill.py', 'tests/test_fill.py')])
    r = w.run()
    assert r['merged'] is False and 'no state-matrix test' in r['why']
    assert w.merges() == [] and w.removed == [] and w.launched == []
    assert [p['kind'] for p in w.posts] == ['exception'] and '#243' in w.posts[0]['reason']
    w.prs = [with_files(full(), 'tangentswarm/fill.py', 'tests/test_fill.py', 'tests/test_fill_matrix.py')]
    assert w.run()['merged'] is True and len(w.merges()) == 1  # a refusal records no merge, so the next pass can merge


def test_an_issue_that_rest_shows_closed_is_not_closed_again():
    """tangentswarm #259: the GraphQL snapshot said OPEN, but "Fixes" closed it on the merge."""
    w = World([full()])
    sh = w.sh

    def rest(argv):
        if argv[:2] == ['gh', 'api'] and argv[2].endswith('/issues/89'):
            w.gh.append(argv)
            return 'closed\n'
        return sh(argv)
    r = w.run(sh=rest)
    assert r['merged'] is True and w.moves() == ['ITEM90', 'ITEM89']
    assert not any(a[:3] == ['gh', 'issue', 'close'] for a in w.gh)


# -- tangentswarm #270: a done report that only waits for review ---------------------------------

RUNNING = check(status='IN_PROGRESS', conclusion=None)


def hold_tools():
    asked, parked = [], []

    def ask(n, head, by, full_, repo=None, sh=None):
        asked.append((n, head, by, repo))
        return {'posted': True, 'kind': 'ask', 'why': 'first ask for this head', 'round': 1}
    return asked, parked, dict(ask=ask, park=lambda pr: parked.append(pr.get('headRefName')) or 'queued the park')


def test_waits_are_a_draft_no_codex_result_and_running_ci_only():
    pr = full(draft=True, comments=[], checks=[RUNNING])
    why = M.problems(pr, HEAD)
    assert len(why) == 3 and M.waits(pr, HEAD) == why and M.only_waits(pr, HEAD, why)
    running = full(comments=[summary(status='running', anyf=None, unres=None)])
    assert M.only_waits(running, HEAD, M.problems(running, HEAD))  # a Codex review that still runs
    for pr in (full(draft=True, comments=[], checks=[check(conclusion='FAILURE')]),  # red CI
               full(draft=True, comments=[summary(anyf=True, unres=True)]),          # Codex findings
               full(draft=True, comments=[], mergeable='CONFLICTING'),               # a conflict
               full(draft=True, comments=[], base='work'),                           # another base
               full(draft=True, state='CLOSED')):                                    # not open
        assert not M.only_waits(pr, HEAD, M.problems(pr, HEAD))
    assert not M.only_waits(full(), HEAD, [])  # no reason is not a wait


@pytest.mark.parametrize('checks', [None, [RUNNING]])
def test_a_draft_with_no_codex_result_is_made_ready_and_parked_with_no_exception(checks):
    w = World([full(draft=True, comments=[], checks=checks)])
    asked, parked, tools = hold_tools()
    r = w.run(**tools)
    assert r['merged'] is False and r['ready'] is True and 'methbot' not in r
    assert w.posts == [] and w.merges() == [] and w.removed == [] and w.wakes == []
    assert ['gh', 'pr', 'ready', '90', '-R', TS] in w.gh
    assert asked == [(90, HEAD, 'p6merge', TS)] and parked == ['p6-done-automerge']
    edits = [a for a in w.gh if a[:3] == ['gh', 'project', 'item-edit']]
    assert len(edits) == 1 and 'ITEM90' in edits[0] and B6.option[board.AUTO_REVIEW] in edits[0]
    assert [x['action'] for x in eventdb.store().rows("source='p6merge'")] == ['ready']


def test_a_ready_pr_in_auto_review_is_not_readied_or_moved_again():
    w = World([full(comments=[])])
    w.cols = [board.AUTO_REVIEW]
    asked, parked, tools = hold_tools()
    r = w.run(**tools)
    assert r['ready'] is True and w.posts == [] and len(asked) == 1 and len(parked) == 1
    assert not any(a[:3] in (['gh', 'pr', 'ready'], ['gh', 'project', 'item-edit']) for a in w.gh)


def failing(w, cmd):
    def sh(argv):
        w.gh.append(argv)
        if argv[:len(cmd)] == cmd:
            raise RuntimeError('rate limit')
        return ''
    return sh


def test_a_failed_ready_stops_the_hold_before_the_move_and_the_park():
    """Codex on PR #272: a failed `gh pr ready` left a draft in Auto Review with its worker parked."""
    w = World([full(draft=True, comments=[])])
    asked, parked, tools = hold_tools()
    w.sh = failing(w, ['gh', 'pr', 'ready'])
    r = w.run(**tools)
    assert r['ready'] is False and r['merged'] is False and 'gh pr ready failed' in r['why']
    assert 'call handoff again' in r['why'] and w.posts == []
    assert asked == [] and parked == [] and not any(a[:3] == ['gh', 'project', 'item-edit'] for a in w.gh)
    assert [x['action'] for x in eventdb.store().rows("source='p6merge'")] == ['not-held']


def test_a_failed_card_move_stops_the_hold_before_the_park():
    w = World([full(draft=True, comments=[])])
    asked, parked, tools = hold_tools()
    w.sh = failing(w, ['gh', 'project', 'item-edit'])
    r = w.run(**tools)
    assert r['ready'] is False and 'card move failed' in r['why'] and parked == [] and w.posts == []


def test_a_failed_codex_ask_does_not_stop_the_hold():
    w = World([full(draft=True, comments=[])])
    asked, parked, tools = hold_tools()

    def ask(*a, **k):
        raise RuntimeError('rate limit')
    r = w.run(**dict(tools, ask=ask))
    assert r['ready'] is True and 'Codex ask failed' in r['why'] and len(parked) == 1


@pytest.mark.parametrize('col', [board.NEEDS_INPUT, board.BLOCKED, board.CANCELED, board.READY])
def test_a_card_a_person_moved_is_never_held(col):
    """Codex on PR #272: the hold moved a card out of Needs Input, Parked or Canceled."""
    w = World([full(draft=True, comments=[])])
    w.cols = [col]
    asked, parked, tools = hold_tools()
    r = w.run(**tools)
    assert r['ready'] is False and f"its card is in {col}" in r['why'] and w.posts == []
    assert w.gh == [] and asked == [] and parked == []


@pytest.mark.parametrize('col', [board.NEEDS_INPUT, board.CANCELED])
def test_a_card_moved_during_the_codex_ask_is_not_moved_or_parked(col):
    w = World([full(draft=True, comments=[])])
    w.cols = [board.IN_PROGRESS, col]  # the read before the move sees the person's move
    asked, parked, tools = hold_tools()
    r = w.run(**tools)
    assert r['ready'] is False and f"its card is in {col}" in r['why'] and len(asked) == 1
    assert parked == [] and not any(a[:3] == ['gh', 'project', 'item-edit'] for a in w.gh)


def test_a_new_head_during_the_hold_stops_it():
    w = World([full(draft=True, comments=[])])
    w.card_heads = [HEAD, OLD]
    asked, parked, tools = hold_tools()
    r = w.run(**tools)
    assert r['ready'] is False and f"head is {OLD[:8]} now" in r['why'] and parked == []


@pytest.mark.parametrize('pr', [
    full(draft=True, comments=[], checks=[check(conclusion='FAILURE')]),  # the issue's test: a draft plus red CI
    full(draft=True, comments=[summary(anyf=True, unres=True)]),          # Codex findings are no wait
    full(draft=True, comments=[], mergeable='CONFLICTING'),
])
def test_a_draft_with_another_failing_check_is_still_an_exception(pr):
    w = World([pr])
    asked, parked, tools = hold_tools()
    r = w.run(**tools)
    assert r['merged'] is False and r['methbot'] is True and 'ready' not in r
    assert len(w.posts) == 1 and w.posts[0]['kind'] == 'exception' and 'the PR is a draft' in w.posts[0]['reason']
    assert asked == [] and parked == [] and not any(a[:3] == ['gh', 'pr', 'ready'] for a in w.gh)


@pytest.mark.parametrize('trigger', ['comment', 'merged'])
def test_only_a_done_report_holds(trigger):
    w = World([full(draft=True, comments=[])])
    asked, parked, tools = hold_tools()
    r = w.run(trigger=trigger, **tools)
    assert r.get('ready') is None and asked == [] and parked == []


def test_the_park_request_is_the_spool_op_park(monkeypatch):
    from tangentswarm import parking, spool
    sent = []
    monkeypatch.setattr(spool, 'submit', lambda op, cwd, **kw: sent.append((op, kw)) or {'queued': 1})
    m = M.P6Merge(TS, 90, HEAD, 'done')
    note = m.request_park({'headRefName': 'p6-x'})
    assert 'queued the park' in note and parking.intent(TS, 90) == 'park'
    assert sent == [('park', dict(mode='park', repo=TS, pr=90, branch='p6-x',
                                  why='its done report waits for review (tangentswarm #270)'))]


# Codex on PR #272 (9382e758): a review result that comes while the hold runs is read again

WAIT = full(draft=True, comments=[])


@pytest.mark.parametrize('late', [
    full(comments=[summary(anyf=True, unres=True)]),           # Codex findings came during the ask
    full(comments=[], checks=[check(conclusion='FAILURE')]),  # red CI came during the ask
])
def test_findings_that_come_during_the_codex_ask_stop_the_move_and_the_park(late):
    w = World([WAIT, late])  # the run's read, then the ask's read and every later read
    asked, parked, tools = hold_tools()
    r = w.run(**tools)
    assert r['ready'] is False and 'no longer only waits' in r['why'] and len(asked) == 1
    assert parked == [] and w.posts == [] and not any(a[:3] == ['gh', 'project', 'item-edit'] for a in w.gh)


def test_findings_that_come_after_the_move_stop_the_park():
    late = full(comments=[summary(anyf=True, unres=True)])
    w = World([WAIT, WAIT, WAIT, late])  # run, ask, before the move: waits; before the park: findings
    asked, parked, tools = hold_tools()
    r = w.run(**tools)
    assert r['ready'] is False and 'no longer only waits' in r['why'] and parked == [] and w.posts == []
    assert any(a[:3] == ['gh', 'project', 'item-edit'] for a in w.gh)  # moved; a move back wakes the worker


def test_a_review_that_still_only_waits_keeps_the_hold():
    w = World([WAIT, full(comments=[summary(status='running', anyf=None, unres=None)])])  # Codex now runs
    asked, parked, tools = hold_tools()
    r = w.run(**tools)
    assert r['ready'] is True and len(parked) == 1 and w.posts == []


# -- tangentswarm #454: the swarm resolves the Codex threads the worker addressed --------------

FIX = 'c' * 40


def addressed(tid='TA', oid=OLD, reply=f'Fixed in {FIX[:9]}.', by=WORKER, resolved=False):
    return {'id': tid, 'isResolved': resolved, 'isOutdated': False, 'comments': {'nodes': [
        {'author': CODEX, 'originalCommit': {'oid': oid}, 'body': 'P1: a bug'},
        {'author': by, 'originalCommit': {'oid': oid}, 'body': reply}]}}


def on_branch(pr, oids=(OLD, FIX, HEAD)):
    return dict(pr, branchCommits={'nodes': [{'commit': {'oid': o}} for o in oids]})


def test_the_merge_read_asks_for_the_thread_bodies_and_the_branch_commits():
    assert 'originalCommit{oid} body' in M.FIELDS and 'branchCommits: commits(last:100)' in M.FIELDS


@pytest.mark.parametrize('trigger', ['done', 'comment'])
def test_a_reply_that_names_a_fix_on_the_branch_is_resolved_when_codex_is_clean(trigger):
    w = World([on_branch(full(threads=[addressed()]))])
    r = w.run(trigger=trigger)
    assert w.resolves == ['TA']
    assert r['merged'] is True  # the read after the resolve has no open thread left
    assert any(f'resolved Codex thread TA (fixed in {FIX[:8]}' in x for x in r['notes'])


@pytest.mark.parametrize('pr', [
    on_branch(full(threads=[addressed()], comments=[])),  # no Codex result on the head
    on_branch(full(threads=[addressed()], comments=[summary(anyf=True, unres=True)])),  # findings
    on_branch(full(threads=[addressed()], comments=[summary(head=OLD)])),  # clean on another head
    on_branch(full(threads=[addressed()]), oids=(OLD, HEAD)),  # the named fix is not on the branch
    on_branch(full(threads=[addressed(reply='Fixed, see the push.')])),  # no commit named
    on_branch(full(threads=[addressed(by={'login': 'someone'})])),  # not the worker's reply
    on_branch(full(threads=[addressed()]), oids=(FIX, OLD, HEAD)),  # the "fix" is older than the finding
    on_branch(full(threads=[addressed(oid=HEAD)])),  # a thread on the head itself
    on_branch(full(threads=[addressed()]), oids=(OLD, FIX)),  # the commit read is not of this head
    on_branch(full(head=OLD, threads=[addressed()])),  # the PR is at another head than the report
], ids=['no-codex', 'codex-findings', 'codex-other-head', 'fix-not-on-branch', 'no-sha', 'other-author',
        'fix-before-finding', 'thread-on-head', 'commits-of-other-head', 'other-head'])
def test_the_thread_stays_open_otherwise(pr):
    w = World([pr])
    r = w.run()
    assert w.resolves == [] and r['merged'] is False
    assert not any('resolved Codex thread' in x for x in r.get('notes') or [])


def test_a_short_sha_that_matches_two_commits_is_no_fix():
    a, b = 'c1234567' + 'a' * 32, 'c1234567' + 'b' * 32
    pr = on_branch(full(threads=[addressed(reply='fixed in c1234567')]), oids=(OLD, a, b, HEAD))
    assert M.addressed_threads(pr, HEAD) == []


def test_the_merged_trigger_never_resolves():
    w = World([on_branch(full(threads=[addressed()]))])
    w.run(trigger='merged')
    assert w.resolves == []


@pytest.mark.parametrize('fails,ok', [(True, True), (False, False)], ids=['mutation-fails', 'not-confirmed'])
def test_a_resolve_that_fails_is_not_counted_and_nothing_merges(fails, ok):
    w = World([on_branch(full(threads=[addressed()]))])
    w.resolve_fails, w.resolve_ok = fails, ok
    r = w.run()
    assert w.resolves == ['TA'] and r['merged'] is False and w.merges() == []
    assert '1 unresolved review thread(s)' in r['why']


def test_an_already_resolved_thread_is_not_resolved_again():
    w = World([on_branch(full(threads=[addressed(resolved=True)]))])
    assert w.run()['merged'] is True and w.resolves == []


def test_a_done_report_sent_twice_resolves_once():
    w = World([on_branch(full(threads=[addressed()]))])
    w.run()
    w.run(trigger='comment')
    assert w.resolves == ['TA']


def test_the_checks_are_read_again_after_the_resolve():
    """Class 1: a push that came while the threads were resolved stops the merge."""
    first = on_branch(full(threads=[addressed()]))
    moved = on_branch(full(head=FIX, threads=[addressed()]), oids=(OLD, FIX))
    w = World([first, moved])
    r = w.run()
    assert w.resolves == ['TA'] and r['merged'] is False and w.merges() == []


def test_two_repos_with_the_same_thread_numbers_resolve_by_their_own_read():
    """Class 4: the resolve uses the node id from this repo's read, never a bare PR number."""
    w = World([on_branch(full(threads=[addressed(tid='TS-THREAD')]))])
    w.run(repo=TS)
    m = World([on_branch(full(threads=[addressed(tid='METH-THREAD')]))])
    m.run(repo=METH)
    assert w.resolves == ['TS-THREAD'] and m.resolves == ['METH-THREAD']


def outdated(t):
    return dict(t, isOutdated=True)


@pytest.mark.parametrize('trigger', ['done', 'comment'])
def test_an_outdated_addressed_thread_is_resolved_when_every_check_already_passes(trigger):
    """Codex on PR #459: an outdated thread with a worker reply does not block the merge, so
    the resolve must run when the checks pass too, not only when one fails."""
    pr = on_branch(full(threads=[outdated(addressed())]))
    assert M.problems(pr, HEAD) == []  # nothing blocks the merge before the resolve
    w = World([pr])
    r = w.run(trigger=trigger)
    assert w.resolves == ['TA'] and r['merged'] is True


def test_an_outdated_thread_with_no_named_fix_still_merges_and_stays_open():
    w = World([on_branch(full(threads=[outdated(addressed(reply='done, thanks'))]))])
    assert w.run()['merged'] is True and w.resolves == []


def test_an_outdated_addressed_thread_is_not_resolved_when_codex_is_not_clean():
    w = World([on_branch(full(threads=[outdated(addressed())], comments=[]))])
    assert w.run()['merged'] is False and w.resolves == []


# -- tangentswarm #568: the Backlog read is kept for BACKLOG_TTL s until an event ------------------

def _backlog_gql(calls, n=30):
    def gql(q, **v):
        calls.append(v.get('n'))
        return {'organization': {'projectV2': {'items': {'nodes': [item(n, board.BACKLOG)],
                                                         'pageInfo': {'hasNextPage': False}}}}}
    return gql


def test_the_backlog_is_read_once_per_ttl_while_no_event_came(monkeypatch):
    monkeypatch.setattr(M, 'BACKLOG_TTL', 60)
    calls = []
    gql = _backlog_gql(calls)
    t = {'now': 1000.0}
    clock = lambda: t['now']
    assert [i['number'] for i in M.cached_backlog(gql, B6, now=clock)] == [30]
    t['now'] = 1030
    assert [i['number'] for i in M.cached_backlog(gql, B6, now=clock)] == [30]
    assert len(calls) == 1                                  # the second pull read nothing
    t['now'] = 1061
    M.cached_backlog(gql, B6, now=clock)
    assert len(calls) == 2                                  # read again after BACKLOG_TTL s


def test_an_event_of_the_board_makes_the_next_pull_read_the_backlog(monkeypatch):
    from tangentswarm import boards
    monkeypatch.setattr(M, 'BACKLOG_TTL', 60)
    calls = []
    gql = _backlog_gql(calls)
    clock = lambda: 1000.0
    M.cached_backlog(gql, B6, now=clock)
    boards.note_event('issues', {'repository': {'full_name': TS}})   # a new issue (webhook)
    M.cached_backlog(gql, B6, now=clock)
    assert len(calls) == 2


def test_cross_board_backlog_uses_the_kept_backlog(monkeypatch):
    monkeypatch.setattr(M, 'BACKLOG_TTL', 60)
    calls = []
    gql = _backlog_gql(calls)
    M.cross_board_backlog(gql, [B6], out=lambda l: None)
    M.cross_board_backlog(gql, [B6], out=lambda l: None)
    assert len(calls) == 1
