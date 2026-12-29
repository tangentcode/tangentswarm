"""tangentswarm #988: one PR may close several Active issues when they are linked as parent and
child, or when Michal or the owner bot approved the combined scope. Every issue it closes is then
taken: by the one-active check, the sanity check, the pickers, the launchers and the hourly
sweep. No network: every GitHub read is a dict."""
import json

import pytest

from test_covered import PTW, TS, Gh, closes, issues, pick
from test_covered import pr as open_pr
from test_oneactive import REPO, B, World, iss, pr
from test_watchdog import T0, Rig, _snap, snap_node

from tangentswarm import board, boardcache, combined, covered as C, localcfg, oneactive as O, sanity, umbrella

PLAN = '## Goal\n\nFaster CI.\n\n## Child issues\n\n- #1416 pick the tests\n- [ ] #1417 more\n'
LINE = 'Combined scope approved: #1415, #1416'


def node(n, body='Fix it.', parent=None, col=board.ACTIVE, **kw):
    d = dict(iss(n, col=col, **kw), body=body)
    d['parent'] = {'number': parent, 'repository': {'nameWithOwner': REPO}} if parent else None
    return d


def human(body, at='2026-12-29T10:00:00Z', login=None):
    from tangentswarm import webhook
    return {'author': {'__typename': 'User', 'login': login or webhook.MICHAL}, 'body': body, 'createdAt': at}


def owner_bot(body, at='2026-12-29T10:00:00Z', repo=REPO):
    from tangentswarm import alerts
    name = sorted(alerts.owner_bot_logins(repo))[0]
    return {'author': {'__typename': 'Bot', 'login': name}, 'body': body, 'createdAt': at}


def combined_pr(closing, comments=(), **kw):
    p = pr(n=1441, closes=closing, **kw)
    p.update(id='PR1441', comments={'nodes': list(comments)})
    return p


@pytest.fixture(autouse=True)
def lock_path(tmp_path, monkeypatch):
    monkeypatch.setattr(O, 'LOCK', tmp_path / 'one-active.lock')


def verdict(closing, comments=()):
    return O.judge(combined_pr(closing), B, REPO, approval=lambda: combined.approved(comments, REPO))


# -- the rule: linked issues ----------------------------------------------------------------------

@pytest.mark.parametrize('closing, kind', [
    ([node(1415, PLAN), node(1416)], 'ok'),                                  # the child list of the body
    ([node(1415), node(1416, parent=1415)], 'ok'),                           # a native sub-issue
    ([node(1415, PLAN), node(1416), node(1417)], 'ok'),                      # a parent and two children
    ([node(1415), node(1416, parent=1415), node(1420, parent=1416)], 'ok'),  # three levels
    ([node(1415, PLAN), node(1416, col='Deferred')], 'ok'),
    ([node(1415, PLAN, col=board.BACKLOG), node(1416), node(1417)], 'ok'),   # through a parent not in Active
    ([node(1416, parent=1415), node(1417, parent=1415)], 'two'),             # siblings, the parent stays open
    ([node(1415, PLAN), node(1416), node(1500)], 'two'),                     # one issue has no link
    ([node(1415, 'See #1416.'), node(1416)], 'two'),                         # a mention is no link
    ([node(1415), node(1416)], 'two'),
])
def test_linked_issues_may_share_one_pr(closing, kind):
    assert verdict(closing)['kind'] == kind


def test_a_parent_with_the_same_number_in_another_repo_is_no_link():
    """Class 4: tangentswarm #1415 is not platform #1415."""
    child = node(1416)
    child['parent'] = {'number': 1415, 'repository': {'nameWithOwner': TS}}
    assert verdict([node(1415), child])['kind'] == 'two'
    assert verdict([node(1415, f'## Child issues\n- {TS}#1416 x\n'), node(1416)])['kind'] == 'two'


def test_children_reads_each_form_of_a_child_item():
    body = ('- #1 before\n## Child issues\n- #2 a, after #9\n1. [x] o/r#3\n* [#4](https://github.com/x/y/issues/4)\n'
            '- https://github.com/o/r/issues/5\n- https://github.com/o/r/pull/6\n- text #7\n## Notes\n- #8\n')
    assert umbrella.children(body, REPO) == {(REPO, 2), ('o/r', 3), (REPO, 4), ('o/r', 5)}
    assert umbrella.children(None, REPO) == set()


# -- the rule: an approved combined scope ---------------------------------------------------------

SIBLINGS = [node(1415), node(1416)]


@pytest.mark.parametrize('body', [
    LINE, f'**{LINE}**', 'Answer: combined scope approved: #1415 and #1416.', 'Yes, I approve the combined scope of #1415 and #1416',
    f'Some context first.\n\n{LINE}, #1500', f'Combined scope is approved: {REPO}#1415, https://github.com/{REPO}/issues/1416'])
def test_michal_or_the_owner_bot_approves_the_combined_scope(body):
    assert verdict(SIBLINGS, [human(body)])['kind'] == 'ok'
    assert verdict(SIBLINGS, [owner_bot(body)])['kind'] == 'ok'


@pytest.mark.parametrize('comment', [
    human(LINE, login='somebody'),
    human('Combined scope approved: #1415'),              # it does not name every Active issue
    human('Combined scope approved'),
    human(f'Combined scope approved: {TS}#1415, {TS}#1416'),  # class 4: another repo's issues
    human(LINE + ' if the tests pass'), human(LINE + '?'),
    human('> ' + LINE), human(f'The worker asks for "{LINE}".'),
    human('Is the combined scope approved for #1415 and #1416?'),
    human('Combined scope not approved: #1415, #1416'),
    human("I don't approve the combined scope of #1415, #1416"),
    human('<!-- swarm-one-active two 1415 1416 -->\n' + LINE),  # the swarm's own comment
])
def test_what_is_no_approval(comment):
    assert verdict(SIBLINGS, [comment])['kind'] == 'two'


def test_the_newest_decision_wins_in_any_order_of_the_read():
    """Class 5: the comments are ordered by their time, not by their place in the answer."""
    yes, no = human(LINE, '2026-12-29T10:00:00Z'), human('Combined scope revoked', '2026-12-29T11:00:00Z')
    again = human(LINE, '2026-12-29T12:00:00Z')
    assert verdict(SIBLINGS, [no, yes])['kind'] == 'two'
    assert verdict(SIBLINGS, [again, no, yes])['kind'] == 'ok'


@pytest.mark.parametrize('body', [
    'Combined scope not approved?', 'Combined scope revoked if #1416 expands further',  # Codex on PR #990
    'Is the combined scope revoked?', 'Revoke the combined scope?', 'Combined scope revoked once #1416 is split',
    'Combined scope refused when the tests fail', 'Reject the combined scope as long as CI is red',
    "I don't approve the combined scope if it grows", 'If the answer is no: combined scope revoked',
    'Combined scope revoked\nif #1416 expands further', 'Combined scope rejected,\nbut only if #1416 grows',
    '> Combined scope revoked', 'The worker wrote "combined scope revoked".'])
def test_a_question_or_a_condition_does_not_end_an_approval(body):
    later = '2026-12-29T11:00:00Z'
    for c in (human(body, later), owner_bot(body, later)):
        assert verdict(SIBLINGS, [human(LINE), c])['kind'] == 'ok'
    w = World(combined_pr(SIBLINGS, [human(LINE), human(body, later)]))
    assert w.fixer().check(1441)['kind'] == 'ok' and w.moves == [] and w.drafts == []


@pytest.mark.parametrize('body', [
    'Combined scope not approved', 'Combined scope revoked.', 'I do not approve the combined scope.',
    'Combined scope not approved until #1416 is split', 'Combined scope revoked, but keep the PR open',
    'Combined scope revoked. Ask me if it is not clear.', 'Combined scope rejected. Can you split it?',
    'Combined scope revoked.\nIf you need help, ask.', 'Answer from minbot: combined scope refused: #1415, #1416'])
def test_a_clear_refusal_ends_an_approval(body):
    assert verdict(SIBLINGS, [human(LINE), human(body, '2026-12-29T11:00:00Z')])['kind'] == 'two'


@pytest.mark.parametrize('body', [
    LINE + '\nif the tests pass', LINE + '\nbut only when CI is green', LINE + '. Only if CI is green.',
    LINE + ' as long as it stays small', LINE + ' unless it grows', 'If the answer is yes: ' + LINE])
def test_a_condition_anywhere_in_an_approval_is_no_approval(body):
    assert verdict(SIBLINGS, [human(body)])['kind'] == 'two'


def test_an_issue_added_after_the_approval_needs_a_new_one():
    assert verdict(SIBLINGS + [node(1500)], [human(LINE)])['kind'] == 'two'


# -- the fixer ------------------------------------------------------------------------------------

def test_the_fixer_leaves_a_linked_pr_alone_and_the_question_names_the_way_out():
    w = World(combined_pr([node(1415, PLAN), node(1416)]))
    assert w.fixer().check(1441)['kind'] == 'ok' and w.calls == [] and w.moves == []
    w = World(combined_pr(SIBLINGS))
    assert w.fixer().check(1441)['kind'] == 'two'
    body = w.comments()[0][-1]
    assert LINE in body and localcfg.HUMAN in body
    # the swarm's question holds the line: it must never approve itself, whoever posts it
    w.pr['comments']['nodes'] = [human(body)]
    assert w.fixer().check(1441)['kind'] == 'two'
    w.pr['comments']['nodes'].append(human(LINE, '2026-12-29T12:00:00Z'))
    assert w.fixer().check(1441)['kind'] == 'ok'


def test_an_approval_on_an_older_comment_page_counts():
    from tangentswarm import shotswaiver
    p = combined_pr(SIBLINGS, [human('later', '2026-12-29T12:00:00Z')])
    p['comments']['pageInfo'] = {'hasPreviousPage': True, 'startCursor': 'c1'}

    def gql(q, **v):
        if q is O.PR_Q:
            return {'repository': {'pullRequest': p}}
        assert q is shotswaiver.OLDER_Q and v == {'id': 'PR1441', 'before': 'c1'}
        return {'node': {'comments': {'pageInfo': {'hasPreviousPage': False}, 'nodes': [human(LINE)]}}}
    w = World(p)
    w.gql = gql
    assert w.fixer().check(1441)['kind'] == 'ok' and w.moves == []


# -- the sanity check -----------------------------------------------------------------------------

def _cards(col=board.IN_PROGRESS):
    base = dict(board=B.number, repo=REPO, draft=True, labels=set())
    return [dict(base, kind='pr', n=1441, col=col, branch='b', closes=[(1415, set()), (1416, set())])] + [
        dict(base, kind='issue', n=n, col=board.ACTIVE, branch=None, closes=[]) for n in (1415, 1416)]


@pytest.mark.parametrize('closing, comments, clean', [
    ([node(1415, PLAN), node(1416)], [], True), (SIBLINGS, [human(LINE)], True), (SIBLINGS, [], False)])
def test_the_sanity_check_agrees_with_the_fixer(closing, comments, clean):
    cards, w = _cards(), World(combined_pr(closing, comments))
    ok = sanity.combined_prs(cards, w.gql)
    found = [f['rule'] for f in sanity.check(cards, [], hold_prs={(REPO, 1441)}, combined=ok)]
    assert found == ([] if clean else ['flow-pr-active-count'])


@pytest.mark.parametrize('closing, clean', [([node(1415, PLAN), node(1416)], True), (SIBLINGS, False)])
def test_the_whole_sanity_pass_uses_the_rule(monkeypatch, closing, clean):
    monkeypatch.setattr(sanity, 'cards_from_snap', lambda snap: _cards(board.NEEDS_INPUT))
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql, b: [])
    found = sanity.gather({'gql': World(combined_pr(closing, col=board.NEEDS_INPUT)).gql}, {}, T0, claudes=[], units=[],
                          parked=[], menus=[], testslots=[], labels=[], failed={})
    assert [f['rule'] for f in found] == ([] if clean else ['flow-pr-active-count'])


def test_a_failed_read_in_the_sanity_check_is_no_finding_and_is_reported():
    def gql(q, **v):
        raise RuntimeError('502')
    failed = {}
    assert sanity.combined_prs(_cards(), gql, failed) == {(REPO, 1441)}
    assert '502' in failed['combined']


# -- the pickers and the launchers ----------------------------------------------------------------

@pytest.mark.parametrize('repo', [PTW, TS])
def test_the_pickers_leave_out_every_issue_of_a_combined_pr(tmp_path, repo):
    gh = Gh({repo: [open_pr(90, '', [closes(1, repo), closes(2, repo)]), open_pr(91, '', [closes(3, repo)])]})
    out = []
    got = C.uncovered(issues(1, 2, 3, 4, repo=repo), lambda i: repo, sh=gh, path=tmp_path / 'c.json', out=out.append)
    assert [i['number'] for i in got] == [3, 4]
    assert len(out) == 2 and all('it is taken' in x for x in out)
    assert gh.comments == [] and gh.moves == []  # it is no doubt: no question


def test_a_cache_record_from_before_988_is_read_again(tmp_path):
    p = tmp_path / 'c.json'
    p.write_text(json.dumps({'repos': {TS: {'closes': {}, 'at': 1000}}}))
    gh = Gh({TS: [open_pr(90, '', [closes(1, TS), closes(2, TS)])]})
    assert C.uncovered(issues(1, repo=TS), lambda i: TS, sh=gh, path=p, now=1001) == []


def test_a_platform_launch_of_a_taken_issue_makes_nothing(tmp_path, monkeypatch):
    """Class 1: the PR got its second closing link after the pick. The launch reads it again."""
    from test_launcher import Run, gate
    from tangentswarm import launcher as L, slots
    monkeypatch.setattr(C, '_gh', Gh({PTW: [open_pr(1441, '', [closes(1415), closes(1416)])]}))
    run = Run()
    lz = L.Launcher(g=gate(), run=run, git_dir=tmp_path, launch=lambda *a, **k: pytest.fail('no start'))
    with pytest.raises(C.Covered, match='it is taken'):
        lz.launch(1416, 'Pick the tests')
    assert run.calls == [] and slots.load()['unstarted'] == {}


def test_a_project_6_pull_of_a_taken_issue_makes_nothing_but_rework_goes_on(tmp_path, monkeypatch):
    from test_tslaunch import World as Launches
    from tangentswarm import tslaunch as L
    monkeypatch.setattr(C, '_gh', Gh({TS: [open_pr(90, '', [closes(98, TS), closes(99, TS)])]}))
    monkeypatch.setattr(L, 'drop_held', lambda *a, **k: None)
    w = Launches(tmp_path)
    with pytest.raises(C.Covered, match='it is taken'):
        w.launcher(by='pull').run()
    assert w.writes() == [] and w.starts == []
    la = w.launcher(by='pull')
    linked = [(90, 'other-work')]
    monkeypatch.setattr(la, 'linked_prs', lambda node: linked)
    assert not la.own_pr_ok({})
    linked[:] = [(90, la.branch_names()[1])]  # a held pull launch that runs again on its own PR
    assert la.own_pr_ok({})
    assert w.launcher().own_pr_ok({})  # rework: not from the pull


# -- the hourly sweep -----------------------------------------------------------------------------

@pytest.mark.parametrize('prs, moved', [
    ([open_pr(1441, '', [closes(n) for n in range(1411, 1417)])], []),  # the snapshot holds only 5 of the 6
    ([open_pr(1441, '', [closes(1415)])], [('ITEM1416', board.BACKLOG)])])
def test_the_sweep_reads_the_open_prs_again_before_it_moves_an_issue(monkeypatch, prs, moved):
    gh = Gh({boardcache.REPO: prs})
    monkeypatch.setattr(C, '_gh', gh)
    r = Rig([snap_node(1416, board.ACTIVE, kind='Issue')], closed=[])
    r.w.sweep_pass(_snap(r), T0)
    assert r.moves == moved


def test_a_failed_read_of_the_open_prs_moves_no_issue(monkeypatch):
    monkeypatch.setattr(C, '_gh', Gh(fail='502'))
    r = Rig([snap_node(1416, board.ACTIVE, kind='Issue')], closed=[])
    out = r.w.sweep_pass(_snap(r), T0)
    assert r.moves == [] and 'the open PRs were not read' in out[0]


@pytest.mark.parametrize('prs, asked', [
    ([open_pr(1441, '', [closes(1415), closes(1416)])], []),  # taken: no hold from an older closed PR
    ([], [1416])])
def test_the_sweep_asks_a_closed_pr_only_when_no_open_pr_closes_the_issue(monkeypatch, prs, asked):
    """With tangentswarm #987: a "close without merging" answer holds an issue that no open PR closes."""
    from tangentswarm import closeanswer
    monkeypatch.setattr(C, '_gh', Gh({boardcache.REPO: prs}))
    seen = []
    monkeypatch.setattr(closeanswer, 'sweep_hold', lambda gql, sh, repo, n, *a: seen.append(n) or f'#{n} held')
    r = Rig([snap_node(1416, board.ACTIVE, kind='Issue')], closed=[])
    out = r.w.sweep_pass(_snap(r), T0)
    assert seen == asked and r.moves == [] and ('#1416 held' in out) == bool(asked)
