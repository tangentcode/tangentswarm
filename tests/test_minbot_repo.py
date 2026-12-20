"""tangentswarm #356: tangentcode/minbot is a third Project 6 repo. Only the [[boards]] repos
list (and its optional keys) makes it one: the webhook takes its events, the Backlog pull and
the launch take its issues, and a done report or MERGE-READY runs p6merge for it. Its PRs have
hold_merge: no tool merges them; Michal merges by hand, and his merge event runs the cleanup.
Every GitHub, tmux and git call is a fake: no network in these tests."""
import pytest

from tangentswarm import board, eventdb, p6merge as M, readymerge as R, slots, webhook as W

import test_p6launch as TL
import test_p6merge as TM
import test_readymerge as TR

MINBOT = 'tangentcode/minbot'
TS = 'tangentcode/tangentswarm'
METH = 'tangentcode/methodology'
HEAD = TM.HEAD
B6 = board.for_repo(TS)


# -- the config -------------------------------------------------------------------------------

@pytest.mark.usefixtures('swarm_made_trees')
def test_minbot_is_a_project_6_swarm_flow_repo_with_its_window_and_checks():
    assert board.for_repo(MINBOT) is B6 and board.is_flow_repo(MINBOT) and MINBOT in board.flow_repos()
    assert B6.window_for(MINBOT) == 'minbot' and 'unittest discover -s tests' in B6.checks_for(MINBOT)
    assert board.worktree_repo('minbot.fix-x') == MINBOT
    assert slots.project6_repo(slots.WORKTREE_PARENT / 'minbot.fix-x') == MINBOT


def test_only_minbot_is_held_and_the_hold_is_keyed_by_the_full_repo_name():
    assert B6.holds_merge(MINBOT)
    assert not B6.holds_merge(TS) and not B6.holds_merge(METH)
    assert not B6.holds_merge('tangentstorm/minbot')  # same name, other owner: not held


def test_hold_merge_true_holds_every_repo_and_a_bad_value_is_refused():
    b = board.Board(9, 'P', 'F', {}, ['x/a', 'x/b'], False, hold_merge=True)
    assert b.holds_merge('x/a') and b.holds_merge('x/b') and not b.holds_merge('x/c')
    assert not board.Board(9, 'P', 'F', {}, ['x/a'], False).holds_merge('x/a')
    for bad in ('x/a', 'yes', {'x/a': True}, [1]):  # a typo must not silently turn the hold off
        with pytest.raises(ValueError):
            board.Board(9, 'P', 'F', {}, ['x/a'], False, hold_merge=bad)


# -- the webhook ------------------------------------------------------------------------------

def test_a_minbot_pr_event_is_a_swarm_event_not_skipped():
    p = {'action': 'opened', 'repository': {'full_name': MINBOT},
         'pull_request': {'number': 3, 'draft': True, 'base': {'ref': 'main'}}}
    (a,) = W.classify('pull_request', p)
    assert a.kind == 'card' and a.args['repo'] == MINBOT
    # an org repo on no board is still skipped
    other = dict(p, repository={'full_name': 'tangentcode/not-on-a-board'})
    acts = W.classify('pull_request', other)
    assert all(a.kind == 'skip' for a in acts) and 'not a swarm repo' in acts[0].why


def test_a_minbot_merge_ready_comment_is_a_p6merge():
    acts = W.classify('issue_comment', TM.comment(MINBOT, f'MERGE-READY {HEAD}\nAll green.'))
    assert [(a.kind, a.pr, a.args['head'], a.args['repo']) for a in acts] == [('p6merge', 90, HEAD, MINBOT)]


def test_a_minbot_merge_event_runs_the_project_6_cleanup_and_no_deploy():
    ran = []
    ex = TM.MergedEx(g={'gql': lambda q, **v: {}},  # #787: the Done labels read finds nothing sh=lambda argv: '', enqueue=lambda argv, by='': None,
                     p6merge=lambda *a, **k: ran.append(a) or {'merged': True, 'notes': ['closed window minbot-90-x']})
    acts = W.classify('pull_request', TM.merged_event(MINBOT))
    assert [a.kind for a in acts] == ['merged', 'p6cleanup']  # deploy runs only for tangentswarm
    for a in acts:
        ex.run(a)
    assert ran == [(MINBOT, 90, HEAD, 'merged')] and ex.errors == []


# -- the Backlog pull and the launch -----------------------------------------------------------

def test_the_backlog_pull_takes_minbot_issues():
    pages = [[TM.item(4, board.BACKLOG, repo=MINBOT, labels=['fast-track']), TM.item(30, board.BACKLOG),
              TM.item(5, board.TRIAGE, repo=MINBOT)]]

    def gql(q, **v):
        return {'organization': {'projectV2': {'items': {'nodes': pages[0], 'pageInfo': {
            'hasNextPage': False, 'endCursor': None}}}}}
    got = M.backlog_issues(gql, B6)
    assert [(i['repo'], i['number']) for i in got] == [(MINBOT, 4), (TS, 30)]


def test_a_minbot_issue_launches_with_minbot_windows_and_its_own_checks(tmp_path):
    w = TL.World(tmp_path, repo=MINBOT)
    w.launcher().run()
    slug = TL.SLUG
    assert w.starts[0][0] == f'minbot-108-{slug}' and w.worktrees == [('minbot', slug)]
    assert ['commit-tree', 'origin/main^{tree}', '-p', 'origin/main', '-m', 'Start work on minbot #98'] in w.gits
    create = [a for a in w.gh if a[:3] == ['gh', 'pr', 'create']]
    assert create[0][:5] == ['gh', 'pr', 'create', '-R', MINBOT]
    text = (tmp_path / 'briefs' / f'minbot-108-{slug}.md').read_text()
    assert 'python -m unittest discover -s tests' in text and 'swarm-tmux' not in text


# -- done / MERGE-READY: the hold ------------------------------------------------------------

def minbot_world(prs):
    removed = []

    def remove(repo, branch, report):
        removed.append((repo, branch))
        return {'state': 'done', 'notes': ['closed window minbot-90-x']}
    w = TM.World(prs, remove=remove, windows=('@1\tminbot-90-done-automerge',))
    w.minbot_removed = removed
    return w


@pytest.mark.parametrize('trigger', ['done', 'comment'])
def test_a_clean_minbot_done_is_never_merged_and_tells_the_owner_bot_once(trigger):
    w = minbot_world([TM.full(closes=((4, 'OPEN', MINBOT),), hrepo=MINBOT)])
    r = w.run(repo=MINBOT, trigger=trigger)
    assert r['merged'] is False and 'hold_merge' in r['why'] and 'Michal merges by hand' in r['why']
    assert w.merges() == [] and w.moves() == [] and w.minbot_removed == [] and w.launched == []
    assert len(w.posts) == 1 and w.posts[0]['kind'] == 'exception' and w.posts[0]['repo'] == MINBOT
    again = w.run(repo=MINBOT, trigger='comment')
    assert again['merged'] is False and len(w.posts) == 1  # deduped per PR and head
    assert [x['action'] for x in eventdb.store().rows("source='p6merge'")] == ['refused', 'refused']


def test_a_held_refusal_records_no_merge_so_michals_merge_event_still_cleans_up():
    """Class 3: the refusal must not mark the head done, or the cleanup after Michal's own
    merge would read 'already merged by the swarm' and skip the card moves and the worker."""
    w = minbot_world([TM.full(closes=((4, 'OPEN', MINBOT),), hrepo=MINBOT)])
    assert w.run(repo=MINBOT)['merged'] is False
    w.prs = [TM.full(state='MERGED', closes=((4, 'OPEN', MINBOT),), hrepo=MINBOT)]  # Michal merged it by hand
    r = w.run(repo=MINBOT, trigger='merged')
    assert r['merged'] is True and not r.get('already') and w.merges() == []
    assert w.moves() == ['ITEM90', 'ITEM4'] and w.minbot_removed == [(MINBOT, 'p6-done-automerge')]
    assert ['gh', 'issue', 'close', '4', '-R', MINBOT, '--reason', 'completed'] in w.gh


def test_the_hold_does_not_touch_the_other_project_6_repos():
    w = TM.World([TM.full()])
    assert w.run(repo=TS)['merged'] is True and len(w.merges()) == 1


# -- swarm-ready-merge: the hold -------------------------------------------------------------

def test_the_ready_merge_never_merges_a_minbot_pr_but_can_send_it_back():
    R.note_staged(MINBOT, 7, TR.S, board.READY)
    m = TR.make([TR.pr(repo=MINBOT)], repo=MINBOT)
    res = m.run()
    assert res['state'] == 'refused' and 'hold_merge' in res['why'] and 'stays in Ready' in res['why']
    assert m.calls == [] and m.ex.moves == [] and m.p6 == []
    m = TR.make([TR.pr(repo=MINBOT)], repo=MINBOT, send_back='Fix the tests.')
    assert m.run()['state'] == 'sent-back' and m.ex.moves == [(7, 'I7', board.IN_PROGRESS)]
