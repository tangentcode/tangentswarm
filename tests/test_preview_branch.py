"""tangentswarm #172 (Michal 2026-12-01 2:04-2:05 PM ET: "We should still just ... delete and reuse
the branches. It should always be based on the current state ... we don't need to keep old
versions of those different branches around." and "once we finally pick a branch that's gonna
go into the human review, all of the others should be deleted."): one preview branch per PR,
<branch>-premerge, rebuilt in place; the others are deleted at Human Review, merge and close;
a one-time cleanup removes the old -vN branches. The git repos are local; GitHub is a fake."""
import json
import subprocess

from tangentswarm import board, flow, previewcleanup as PC, webhook as W

from test_premerge import make, remote, run
from test_webhook import REPO, Fake, pr

RD, ST, HR, IP = board.READY, board.STAGING, board.HUMAN_REVIEW, board.IN_PROGRESS


def heads(s, origin, prefix):
    out = run(s.dir, 'ls-remote', '--heads', str(origin), f'refs/heads/{prefix}*')
    return sorted(line.split()[1][len('refs/heads/'):] for line in out.splitlines() if line.strip())


def push(w, origin, sha, name):
    run(w, 'push', '-q', '-f', str(origin), f'{sha}:refs/heads/{name}')


def ancestor(s, a, b):
    return subprocess.run(['git', '--git-dir', s.dir, 'merge-base', '--is-ancestor', a, b]).returncode == 0


# --- one fixed name, rebuilt in place --------------------------------------------

# --- never overwrite a branch that heads another open PR (Codex on PR #173) ------------

def test_push_preview_raises_on_a_taken_or_protected_name(world):
    """The last guard: push_preview itself refuses an open PR head and a protected name."""
    w, s, h, origin = world
    f, _ = make(world)
    f.g['open_pr_heads'] = lambda: {'b9-premerge'}
    for name in ('b9-premerge', 'main', 'work', ''):
        try:
            f.push_preview(s, h['z'], name)
        except RuntimeError as e:
            assert 'refused' in str(e)
        else:
            raise AssertionError(f'{name!r} was pushed')
    assert remote(s, origin, 'b9-premerge') is None


# --- Human Review keeps one preview, deletes the others ---------------------------

def test_preview_names_and_the_delete_filter():
    assert flow.preview_branch('ptw-quiz') == 'ptw-quiz-premerge'
    assert flow.is_preview('b', 'b-premerge') and flow.is_preview('b', 'b-v12')
    assert not any(flow.is_preview('b', x) for x in ('b', 'b-v', 'b-vx', 'b-v1-old', 'bb-v1', 'c-premerge', ''))
    assert not flow.is_preview('', '-premerge') and not flow.is_preview('ma', 'main')
    assert flow.previews_to_delete('b', ['b-v1', 'b-v2', 'b-premerge', 'b', 'x-v1'], keep=['b-v2'],
                                   open_heads={'b-premerge'}) == ['b-v1']


# --- merge and close delete the preview branch ------------------------------------

def gh_fake(refs, open_heads=''):
    calls = []

    def sh(argv):
        calls.append(argv)
        if 'matching-refs' in ' '.join(argv):
            return json.dumps([{'ref': f'refs/heads/{b}'} for b in refs])
        if 'pulls?state=open' in ' '.join(argv):
            return open_heads
        return '{}'
    return sh, calls


def deleted(calls):
    return [c[-1].rsplit('/heads/', 1)[1] for c in calls if c[:4] == ['gh', 'api', '-X', 'DELETE']]


def test_a_merge_deletes_its_preview_branch():
    sh, calls = gh_fake(['ptw-quiz-premerge', 'ptw-quiz-v3', 'ptw-quiz-v4', 'ptw-quiz-x'], 'ptw-quiz-v4')
    ex = Fake(col=board.HUMAN_REVIEW)
    ex.sh = sh
    flow.set_pruned(540, 'ptw-quiz-premerge')
    assert ex.delete_vn(540, 'ptw-quiz') == ['ptw-quiz-premerge', 'ptw-quiz-v3']
    assert deleted(calls) == ['ptw-quiz-premerge', 'ptw-quiz-v3'] and flow.load_pruned() == {}
    assert any(c[2] == f'repos/{W.REPO}/git/matching-refs/heads/ptw-quiz-' for c in calls if len(c) > 2)


def test_a_merge_event_runs_the_preview_delete():
    p = {'action': 'closed', 'repository': REPO,
         'pull_request': dict(pr(540, merged=True), head={'sha': 'a' * 40, 'ref': 'ptw-quiz'})}
    (a,) = [x for x in W.classify('pull_request', p) if x.kind == 'merged']
    sh, calls = gh_fake(['ptw-quiz-premerge'])
    ex = Fake(col=board.HUMAN_REVIEW)
    ex.sh = sh
    ex.closing_issues = lambda n: []
    flow.save_premerge({'540': dict(vbranch='ptw-quiz-premerge')})
    ex.run(a)
    assert deleted(calls) == ['ptw-quiz-premerge'] and flow.load_premerge() == {}


def test_a_close_without_a_merge_deletes_its_preview_branch_and_record():
    p = {'action': 'closed', 'repository': REPO,
         'pull_request': dict(pr(541), head={'sha': 'a' * 40, 'ref': 'gone'})}
    a, issues = W.classify('pull_request', p)  # tangentswarm #679: then its open issues
    assert a.kind == 'closed' and a.args['branch'] == 'gone' and issues.kind == 'closed_issue'
    fork = dict(p, pull_request=dict(p['pull_request'], head={'sha': 'a' * 40, 'ref': 'gone',
                                                              'repo': {'full_name': 'someone/platform'}}))
    assert W.classify('pull_request', fork)[0].args['branch'] is None
    sh, calls = gh_fake(['gone-premerge', 'gone-v2'])
    ex = Fake(col=board.READY)
    ex.sh = sh
    flow.save_premerge({'541': dict(vbranch='gone-premerge'), '9': dict(vbranch='b9-premerge')})
    ex.run(a)
    assert deleted(calls) == ['gone-premerge', 'gone-v2'] and list(flow.load_premerge()) == ['9']


def live(state):
    """A gql fake for Executor.live_state: the PR or issue is in state now."""
    def gql(q, **v):
        if state is Exception:
            raise RuntimeError('gql down')
        return {'repository': {'s': {'state': state} if state else None}}
    return gql


def closed_event(n=541, ref='gone'):
    p = {'action': 'closed', 'repository': REPO, 'pull_request': dict(pr(n), head={'sha': 'a' * 40, 'ref': ref})}
    a, _ = W.classify('pull_request', p)  # tangentswarm #679: 'closed', then 'closed_issue'
    return a


def test_a_late_close_after_a_reopen_keeps_the_previews_record_card_and_launch():
    """Codex on PR #173 (class 5): the PR was reopened before its 'closed' event was handled.
    The handler reads the live state: open, so nothing of the reopened PR is touched."""
    from tangentswarm import slots
    sh, calls = gh_fake(['gone-premerge'])
    ex = Fake(col=board.IN_PROGRESS)
    ex.sh, ex._g['gql'] = sh, live('OPEN')
    flow.save_premerge({'541': dict(vbranch='gone-premerge')})
    slots.unstarted_add(541, branch='gone', brief='', issue=5)
    ex.run(closed_event())
    assert calls == [] and list(flow.load_premerge()) == ['541'] and '541' in slots.load()['unstarted']
    assert ex.errors == [] and any('stale event' in d for d in ex.done)
    ex._g['gql'] = live('CLOSED')  # still closed: the cleanup runs
    ex.run(closed_event())
    assert deleted(calls) == ['gone-premerge'] and flow.load_premerge() == {}


def test_a_close_whose_state_cannot_be_read_deletes_nothing():
    """Class 3: a failed state read is no guess that the PR is closed: no delete, a wake."""
    sh, calls = gh_fake(['gone-premerge'])
    ex = Fake(col=board.READY)
    ex.sh, ex._g['gql'] = sh, live(Exception)
    flow.save_premerge({'541': dict(vbranch='gone-premerge')})
    ex.run(closed_event())
    assert deleted(calls) == [] and list(flow.load_premerge()) == ['541'] and ex.wakes


def test_previews_of_a_branch_that_heads_an_open_pr_are_never_deleted():
    """Neighbor (Codex on PR #173): a late merge or close of PR 540 on 'ptw-quiz', while an open
    PR (540 reopened, or a new PR on the same branch name) has 'ptw-quiz' as its head: its
    previews belong to that open PR."""
    sh, calls = gh_fake(['ptw-quiz-premerge', 'ptw-quiz-v3'], 'ptw-quiz\nother')
    ex = Fake(col=board.DONE)
    ex.sh = sh
    assert ex.delete_vn(540, 'ptw-quiz') == [] and deleted(calls) == []
    assert any('kept the previews of ptw-quiz' in d for d in ex.done)


# --- the one-time cleanup ---------------------------------------------------------

PRS = [dict(number=643, state='open', branch='quiz'), dict(number=500, state='closed', branch='old'),
       dict(number=501, state='closed', branch='old-v2'), dict(number=600, state='open', branch='norec')]
NAMES = ['main', 'work', 'quiz', 'quiz-v1', 'quiz-v2', 'quiz-v148', 'quiz-premerge', 'old-v1', 'old-v2',
         'old-premerge', 'norec-v1', 'stray-v4', 'quiz-vx']


def test_the_cleanup_plan_deletes_closed_and_older_vn_and_keeps_the_current_one():
    res = PC.plan(NAMES, PRS, {'643': dict(vbranch='quiz-v148')})
    assert res['closed'] == ['old-premerge', 'old-v1']
    assert res['stale'] == ['norec-v1', 'quiz-v1', 'quiz-v2']
    assert res['current'] == ['quiz-premerge', 'quiz-v148']
    assert res['head'] == ['old-v2'] and res['unknown'] == ['stray-v4']


def test_the_cleanup_is_a_dry_run_by_default_and_never_deletes_an_open_pr_head():
    def fake(refs_extra=()):
        calls = []

        def sh(*argv, check=True, who=''):
            calls.append(argv)
            j = ' '.join(argv)
            out = ''
            if 'matching-refs' in j:
                out = '\n'.join(f'refs/heads/{b}' for b in NAMES + list(refs_extra))
            elif 'pulls?state=all' in j:
                out = '\n'.join(json.dumps(dict(p, repo='tangentcode/platform')) for p in PRS)
            return subprocess.CompletedProcess(argv, 0, out, '')
        return sh, calls
    sh, calls = fake()
    out = []
    res = PC.run(sh=sh, out=out.append, recs={'643': dict(vbranch='quiz-v148')}, open_heads=lambda: set())
    assert not [c for c in calls if '-X' in c] and res['deleted'] == []
    assert out[0].startswith('preview cleanup of tangentcode/platform: would delete 5 branch(es): 2 of merged or '
                             'closed PRs, 3 older ones of open PRs; kept 2 current')
    sh, calls = fake()
    out = []
    res = PC.run(apply=True, sh=sh, out=out.append, recs={'643': dict(vbranch='quiz-v148')},
                 open_heads=lambda: {'quiz-v2'})  # it became an open PR head since the plan
    assert res['deleted'] == ['old-premerge', 'old-v1', 'norec-v1', 'quiz-v1'] and 'quiz-v2' in res['head']
    assert [c[-1].rsplit('/heads/', 1)[1] for c in calls if '-X' in c] == res['deleted']
    assert len([line for line in out if line.startswith('preview cleanup')]) == 1  # the counts, once
