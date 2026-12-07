"""tangentswarm #172 (Michal 2026-12-01 2:04-2:05 PM ET: "We should still just ... delete and reuse
the branches. It should always be based on the current state ... we don't need to keep old
versions of those different branches around." and "once we finally pick a branch that's gonna
go into the human review, all of the others should be deleted."): one preview branch per PR,
<branch>-premerge, rebuilt in place; the others are deleted at Human Review, merge and close;
a one-time cleanup removes the old -vN branches. The git repos are local; GitHub is a fake."""
import json
import subprocess

from tangentswarm import board, flow, previewcleanup as PC, webhook as W

from test_premerge import card, make, remote, resolve_on, run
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

def test_two_rebuilds_reuse_the_same_preview_branch(world):
    """A rebuild (#1 leaves Human Review, so future main changes) force-pushes the SAME
    b9-premerge from the current future main: no -v1, -v2, and the record tracks the new tip."""
    w, s, h, origin = world
    f, _ = make(world)
    v1 = f.premerge({HR: [card(1, HR, h['hr1'])], RD: [card(9, RD, h['z'])]}, s)[9]
    assert heads(s, origin, 'b9') == ['b9-premerge'] and remote(s, origin, 'b9-premerge') == v1
    f2, _ = make(world)
    v2 = f2.premerge({ST: [card(2, ST, h['st2'])], RD: [card(9, RD, h['z'])]}, s)[9]
    assert v2 != v1 and heads(s, origin, 'b9') == ['b9-premerge'] and remote(s, origin, 'b9-premerge') == v2
    assert not ancestor(s, v1, v2) and ancestor(s, h['st2'], v2)  # the current state, not the old tip
    rec = flow.load_premerge()['9']
    assert rec['vbranch'] == 'b9-premerge' and rec['tip'] == v2


def test_a_rebuild_resets_a_worker_resolved_preview_branch(world):
    """#7's worker resolved the conflict on b7-premerge. #1 then leaves the queue, so #7 is
    rebuilt cleanly on main: the push is forced over the resolved tip, still one branch."""
    w, s, h, origin = world
    f, sent = make(world)
    cols = {HR: [card(1, HR, h['hr1'])], RD: [card(7, RD, h['c'])]}
    f.premerge(cols, s)
    assert 'git switch -C b7-premerge origin/b7-premerge' in sent[0][1]
    resolved = resolve_on(w, origin, 'b7-premerge', h['c'])
    f.premerge(cols, s)
    assert flow.load_premerge()['7']['tip'] == resolved
    f2, _ = make(world)
    tip = f2.premerge({RD: [card(7, RD, h['c'])]}, s)[7]
    assert tip and tip != resolved and remote(s, origin, 'b7-premerge') == tip
    assert heads(s, origin, 'b7-') == ['b7-premerge']


def test_a_rebuild_relays_again_on_the_same_branch_name(world):
    """The relay token names the build (its seed), not only the branch: a new conflict build
    on the reused name reaches the worker again, the same build does not."""
    w, s, h, origin = world
    run(w, 'checkout', '-q', '-b', 'c2', h['main'])
    (w / 'b.txt').write_text('C2\n')
    run(w, 'add', '.')
    run(w, 'commit', '-qm', 'c2')
    c2 = run(w, 'rev-parse', 'HEAD')
    f, sent = make(world)
    f.premerge({HR: [card(1, HR, h['hr1'])], RD: [card(7, RD, h['c'])]}, s)
    f.premerge({HR: [card(1, HR, h['hr1'])], RD: [card(7, RD, h['c'])]}, s)
    assert len(sent) == 1
    f2, sent2 = make(world)
    f2.premerge({HR: [card(1, HR, h['hr1'])], RD: [card(7, RD, c2)]}, s)  # a new head: a new build
    assert len(sent2) == 1 and 'b7-premerge' in sent2[0][1] and heads(s, origin, 'b7-') == ['b7-premerge']


def test_a_rebuild_deletes_the_old_vn_its_record_named(world):
    """A record from before #172 names b9-v3, built on #5, which left the queue. The rebuild moves #9 to b9-premerge and deletes
    b9-v3. Other -vN are left for Human Review, the merge or the one-time cleanup."""
    w, s, h, origin = world
    push(w, origin, h['z'], 'b9-v3')
    push(w, origin, h['z'], 'b9-v1')
    flow.save_premerge({'9': dict(head=h['z'], base='old #5@5555', vbranch='b9-v3', tip=h['z'], status='ready')})
    f, _ = make(world)
    tip = f.premerge({HR: [card(1, HR, h['hr1'])], RD: [card(9, RD, h['z'])]}, s)[9]
    assert heads(s, origin, 'b9-') == ['b9-premerge', 'b9-v1'] and remote(s, origin, 'b9-premerge') == tip
    assert any('#9: deleted preview branch(es) b9-v3' in d for d in f.did)


# --- never overwrite a branch that heads another open PR (Codex on PR #173) ------------

def test_a_clean_build_never_overwrites_a_preview_name_that_heads_an_open_pr(world):
    """b9-premerge is the head of another open PR. #9's clean build refuses: the branch keeps
    its commit, no record is written, and #9 is not merge-ready."""
    w, s, h, origin = world
    push(w, origin, h['st2'], 'b9-premerge')
    f, sent = make(world)
    f.g['open_pr_heads'] = lambda: {'b9-premerge'}
    got = f.premerge({HR: [card(1, HR, h['hr1'])], RD: [card(9, RD, h['z'])]}, s)
    assert got[9] is None and remote(s, origin, 'b9-premerge') == h['st2']
    assert '9' not in flow.load_premerge() and not sent
    assert any('#9: not pre-merged: b9-premerge heads an open PR' in n for n in f.notes)
    assert 'b9-premerge' in f.blocked[9]


def test_a_conflict_build_never_overwrites_a_preview_name_that_heads_an_open_pr(world):
    """#7 conflicts, so its build would reset b7-premerge to future main alone. The name
    heads an open PR: nothing is pushed, no record, no relay to the worker."""
    w, s, h, origin = world
    push(w, origin, h['z'], 'b7-premerge')
    f, sent = make(world)
    f.g['open_pr_heads'] = lambda: {'b7-premerge'}
    f.premerge({HR: [card(1, HR, h['hr1'])], RD: [card(7, RD, h['c'])]}, s)
    assert remote(s, origin, 'b7-premerge') == h['z'] and '7' not in flow.load_premerge() and not sent


def test_no_build_when_the_open_pr_list_cannot_be_read(world):
    """No write blind: when the open PR heads cannot be read, the build is refused."""
    w, s, h, origin = world
    f, _ = make(world)

    def boom():
        raise RuntimeError('gh down')
    f.g['open_pr_heads'] = boom
    assert f.premerge({RD: [card(9, RD, h['z'])]}, s)[9] is None
    assert remote(s, origin, 'b9-premerge') is None and '9' not in flow.load_premerge()
    assert any('open PR heads cannot be read' in n for n in f.notes)


def test_a_resolve_is_not_read_from_a_preview_name_that_now_heads_an_open_pr(world):
    """#7's worker got b7-premerge; later that name heads another open PR. Its tip is that
    PR's work, not a resolve: #7 is not merge-ready, and its worker is not told again."""
    w, s, h, origin = world
    f, sent = make(world)
    cols = {HR: [card(1, HR, h['hr1'])], RD: [card(7, RD, h['c'])]}
    f.premerge(cols, s)
    resolve_on(w, origin, 'b7-premerge', h['c'])
    f2, sent2 = make(world)
    f2.g['open_pr_heads'] = lambda: {'b7-premerge'}
    assert f2.premerge(cols, s)[7] is None and not sent2
    assert flow.load_premerge()['7']['status'] == 'conflict'
    assert any('b7-premerge heads an open PR' in n for n in f2.notes)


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

def test_a_pr_moving_into_human_review_deletes_its_other_preview_branches(world):
    """#1 enters Human Review; its record names b1-v2 (the tip that went into work). Every
    other preview branch of b1 is deleted, except one that heads an open PR. Once per PR."""
    w, s, h, origin = world
    for b in ('b1-v1', 'b1-v2', 'b1-v5', 'b1-premerge', 'b1-v2-old', 'b1'):
        push(w, origin, h['hr1'], b)
    flow.save_premerge({'1': dict(head=h['hr1'], base='k', vbranch='b1-v2', tip=h['hr1'], status='ready')})
    f, _ = make(world)
    f.g['open_pr_heads'] = lambda: {'b1', 'b1-v5'}
    f.premerge({HR: [card(1, HR, h['hr1'])]}, s)
    assert heads(s, origin, 'b1') == ['b1', 'b1-v2', 'b1-v2-old', 'b1-v5']
    assert any('#1: deleted preview branch(es) b1-premerge, b1-v1' in d for d in f.did)
    assert any('kept b1-v5: it heads an open PR' in n for n in f.notes)
    assert flow.load_pruned() == {'1': 'b1-v2'}
    push(w, origin, h['hr1'], 'b1-v9')  # not looked at again: one prune per PR
    f2, _ = make(world)
    f2.premerge({HR: [card(1, HR, h['hr1'])]}, s)
    assert 'b1-v9' in heads(s, origin, 'b1') and not any('deleted' in d for d in f2.did)


def test_human_review_prune_is_a_no_op_in_a_dry_run_and_when_the_pr_list_fails(world):
    w, s, h, origin = world
    push(w, origin, h['hr1'], 'b1-v1')
    f, _ = make(world, dry=True)
    f.premerge({HR: [card(1, HR, h['hr1'])]}, s)
    assert heads(s, origin, 'b1-') == ['b1-v1'] and any('would delete preview branch(es) b1-v1' in d for d in f.did)
    assert flow.load_pruned() == {}
    f2, _ = make(world)

    def boom():
        raise RuntimeError('gh down')
    f2.g['open_pr_heads'] = boom
    f2.premerge({HR: [card(1, HR, h['hr1'])]}, s)
    assert heads(s, origin, 'b1-') == ['b1-v1'] and flow.load_pruned() == {}  # the next pass tries again
    assert any('preview branches not deleted: RuntimeError: gh down' in n for n in f2.notes)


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
    (a,) = W.classify('pull_request', p)
    assert a.kind == 'closed' and a.args['branch'] == 'gone'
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
    (a,) = W.classify('pull_request', p)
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
