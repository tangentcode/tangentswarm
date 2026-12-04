"""tangentswarm #191 (methodology #177): a Final Review column after Staging, next to Human
Review. A PR with the human-review label (on it or on an issue it closes) goes to Human Review;
every other PR goes to Final Review, where the manager agent of the board approves and merges
it. The two columns have separate slots with the same cap. A board with no Final Review option
id in the config sends every PR to Human Review, as before. No network: fakes only."""
import pytest

from tangentswarm import board, boardflow, boards, fill, flow, labels, promoted as P, sanity, status_api, webhook as W

FR, HR, ST, RD, IP = board.FINAL_REVIEW, board.HUMAN_REVIEW, board.STAGING, board.READY, board.IN_PROGRESS
B6 = next(b for b in board.BOARDS if b.number == 6)
LBL = board.HUMAN_REVIEW_LABEL


@pytest.fixture
def fr(monkeypatch):
    """Both boards have a Final Review option id (the real config, once the column exists)."""
    for b in board.BOARDS:
        monkeypatch.setitem(b.option, FR, f'opt{b.number}-final-review')
        monkeypatch.setitem(board.BY_ID, f'opt{b.number}-final-review', FR)
    monkeypatch.setitem(board.OPTION, FR, board.DEFAULT.option[FR])


def card(n, col=None, labels=(), closes=(), **kw):
    return dict(number=n, head=f'{n:040d}', item=f'I{n}', col=col, labels=list(labels), closes=list(closes),
                draft=False, **kw)


# -- the route ------------------------------------------------------------------------------------

def test_without_a_final_review_option_every_pr_goes_to_human_review():
    assert not board.has_final_review() and board.review_cols() == (HR,)
    assert board.review_col(card(1)) == HR and board.review_col(card(2, labels=[LBL])) == HR


def test_the_label_on_the_pr_or_on_an_issue_it_closes_picks_human_review(fr):
    assert board.review_cols() == (FR, HR) and board.review_cols(B6) == (FR, HR)
    assert board.review_col(card(1)) == FR
    assert board.review_col(card(2, labels=['fast-track'])) == FR
    assert board.review_col(card(3, labels=[LBL])) == HR
    assert board.review_col(card(4, labels=['Human-Review'])) == HR  # the same label, any case
    assert board.review_col(card(5, closes=[{'number': 9, 'labels': [LBL]}])) == HR
    assert board.review_col(card(6, closes=[9])) == FR  # bare issue numbers carry no labels
    assert board.review_col(7) == FR  # a bare PR number: no label
    assert board.review_col(card(8, labels=['human-reviewed'])) == FR  # no other label counts


def test_a_fast_track_ticket_is_released_when_its_pr_enters_final_review():
    items = [dict(number=40, kind='PullRequest', state='OPEN', col=FR, labels=['fast-track'], closes=[]),
             dict(number=41, kind='PullRequest', state='OPEN', col=RD, labels=['fast-track'], closes=[])]
    assert board.ft_candidates(items) == {41: board.FT_STAGES.index(RD)}


# -- the fill routine (Project 4) -----------------------------------------------------------------

def cols(fr_=0, hr=0, st=(), rd=()):
    return {FR: [card(100 + i, FR) for i in range(fr_)], HR: [card(150 + i, HR) for i in range(hr)],
            ST: list(st), RD: list(rd)}


def test_the_plan_fills_each_review_column_from_its_own_staging_prs(fr):
    st = [card(200, ST), card(201, ST, labels=[LBL])]
    pl = fill.plan(cols(0, 0, st), hr_target=2, staging_target=2)
    assert pl.by == {FR: (0, 1, 1), HR: (0, 1, 0)} and pl.promote == 2
    # Final Review is full: its Staging PR waits; the human-review one still moves
    pl = fill.plan(cols(2, 0, st), hr_target=2, staging_target=2)
    assert pl.by[FR] == (2, 0, 0) and pl.by[HR] == (0, 1, 0) and pl.promote == 1


def test_the_human_review_gap_asks_for_a_pull_only_while_ready_has_such_a_pr(fr):
    # nothing asks for the human: the plan is the one of a board with one review column
    pl = fill.plan(cols(0, 0, (), [card(300, RD)]), hr_target=2, staging_target=2)
    assert (pl.promote, pl.direct, pl.pull) == (0, 2, 4)
    pl = fill.plan(cols(0, 0, (), [card(300, RD), card(301, RD, labels=[LBL])]), hr_target=2, staging_target=2)
    assert pl.by[HR] == (0, 0, 1) and (pl.direct, pl.pull) == (3, 5)


def test_landing_sends_a_pulled_pr_to_its_own_column_while_it_has_a_slot(fr):
    plain, asks = card(7, RD), card(8, RD, labels=[LBL])
    assert fill.landing(cols(), hr_target=2, pr=plain) == FR
    assert fill.landing(cols(), hr_target=2, pr=asks) == HR
    assert fill.landing(cols(2), hr_target=2, pr=plain) == ST
    assert fill.landing(cols(2), hr_target=2, pr=asks) == HR      # separate slots
    assert fill.landing(cols(0, 2), hr_target=2, pr=asks) == ST
    assert fill.landing(cols(1, 0, [card(9, ST)]), hr_target=2, pr=plain) == ST  # a Staging PR is ahead of it
    assert fill.landing(cols(1, 0, [card(9, ST, labels=[LBL])]), hr_target=2, pr=plain) == FR


def test_a_pulled_pr_lands_in_final_review_or_human_review_by_its_label(fr, monkeypatch):
    from test_refill import TEMPLATE_BODY, G, Scratch, make, pull, ready_card
    monkeypatch.setattr(flow, 'HR_TARGET', 2)
    g = G(files=('docs/x.md',), body=TEMPLATE_BODY)
    g['OPT'] = dict(g['OPT'], **{FR: 'z'})
    f = make(g)
    prs = {7: ready_card(7), 8: dict(ready_card(8), labels=[LBL]), 9: ready_card(9)}
    for n in (7, 8, 9):
        f.advance(pull(n), prs, scratch=Scratch())
    assert g.moves == [('I7', FR), ('I8', HR), ('I9', FR)]
    assert f.did[0] == 'did: #7 Ready -> Final Review (pre-merged tip in work; no gate re-run)'


# -- the promote fast path (Project 4) ------------------------------------------------------------

@pytest.fixture
def gated(tmp_path, monkeypatch):
    from test_promoted import G, detail
    heads = {n: f'{n:040d}' for n in (5, 6, 7)}
    g = G(tmp_path, details={n: detail(n, h) for n, h in heads.items()})
    g['OPT'] = {c: c for c in (FR, HR, ST)}
    (tmp_path / 'hr.log').write_text(''.join(f"2026-11-13T19:00:00-05:00\tapply\t#{n}\t{h[:8]}\tPASS\tfail=-\tc\n"
                                             for n, h in heads.items()))
    monkeypatch.setattr(flow, 'merge_commit', lambda s, a, b, m: f'{a}+{b}')
    return g


def test_the_fast_path_moves_each_staging_pr_into_its_own_review_column(fr, gated):
    c = {FR: [card(1, FR), card(2, FR)], HR: [],
         ST: [card(5, ST), card(6, ST, labels=[LBL]), card(7, ST)]}
    p = P.Promoter(g=gated)
    assert p.fast_path(c, reread=lambda: c) == [6]  # Final Review is full: #5 and #7 wait
    assert gated.moves == [('I6', HR)]
    assert any(n == 5 and 'Final Review is full' in w for n, _, w in p.left)


def test_the_fast_path_fills_final_review_with_unlabeled_prs(fr, gated):
    c = {FR: [], HR: [], ST: [card(5, ST), card(6, ST), card(7, ST)]}
    assert P.Promoter(g=gated).fast_path(c, reread=lambda: c) == [5, 6]
    assert gated.moves == [('I5', FR), ('I6', FR)]
    assert P.needs_promotion(c) and not P.needs_promotion({FR: c[ST][:2], ST: c[ST][2:]})


def test_hr_gate_moves_into_human_review_are_sent_back_to_staging_without_the_label(fr):
    moved = []
    g = {'move': lambda i, col: moved.append((i, col)), 'OPT': {ST: 'x', HR: 'y'}}
    assert board.reroute_gate_move(g, card(5, HR), 5) == ST and moved == [('I5', ST)]
    assert board.reroute_gate_move(g, card(6, HR, labels=[LBL]), 6) is None and moved == [('I5', ST)]


# -- Project 6: Ready -> the review column -------------------------------------------------------

def test_project_6_promotes_each_ready_pr_into_its_own_review_column(fr, monkeypatch):
    from test_boards import Adv, pr
    from tangentswarm import advance as A
    from test_webhook import codex_pr
    monkeypatch.setattr(A, 'codex_details', lambda gql, n, repo=None: dict(
        codex_pr('h' * 40, clean=True), isDraft=False, mergeable='MERGEABLE', body='', baseRefName='main'))
    monkeypatch.setattr(A, 'check_runs', lambda h, repo=None: [{'name': 't', 'status': 'completed',
                                                               'conclusion': 'success'}])
    c = {FR: [pr(1)], HR: [], RD: [pr(20), pr(21, labels=[LBL]), pr(22), pr(23)]}
    adv = Adv(c)
    monkeypatch.setattr(boards, 'open_prs', lambda gql, b: adv.cols)
    moved = []
    monkeypatch.setattr(board, 'move_card', lambda g, item, col, sh=None, n=None, b=None: moved.append((item, col)))
    assert boardflow.promote(adv, B6) == [20, 21]
    assert moved == [('I20', FR), ('I21', HR)]
    assert any('#22 stays in Ready: Final Review is full' in line for line in adv.lines)


# -- the webhook: the manager agent sends a change back ------------------------------------------

def test_a_move_from_final_review_to_in_progress_refills_and_relays(fr):
    p = {'action': 'edited', 'sender': {'login': W.MICHAL},
         'projects_v2_item': {'content_node_id': 'PR_x', 'project_node_id': board.PROJECT_ID},
         'changes': {'field_value': {'field_node_id': board.STATUS_FIELD, 'from': {'id': board.OPTION[FR]},
                                     'to': {'id': board.OPTION[IP]}}}}
    acts = W.classify('projects_v2_item', p)
    assert [a.kind for a in acts] == ['cascade', 'reject'] and acts[0].args['freed']
    assert acts[1].args['frm'] == FR
    p['changes']['field_value']['to'] = {'id': board.OPTION[board.DONE]}
    (a,) = W.classify('projects_v2_item', p)
    assert a.kind == 'cascade' and a.args['freed']


def test_the_relay_says_the_manager_agent_sent_it_back_from_final_review():
    from test_webhook import _node_fake
    ex = _node_fake('PullRequest')
    ex.run(W.Action('reject', 0, 'x', dict(node='PR_x', board=board.DEFAULT.number, frm=FR)))
    assert ex.relays and 'the manager agent sent it back from Final Review' in ex.relays[0][1]
    ex = _node_fake('PullRequest')
    ex.run(W.Action('reject', 0, 'x', dict(node='PR_x', board=board.DEFAULT.number)))
    assert 'Michal sent it back from Human Review' in ex.relays[0][1]


# -- the label copy, sanity, status ---------------------------------------------------------------

def test_label_sync_copies_human_review_from_the_issue_like_fast_track():
    issue = {'labels': {'nodes': [{'name': LBL}, {'name': 'fast-track'}]},
             'timelineItems': {'nodes': [{'actor': {'__typename': 'User', 'login': 'tangentstorm'}, 'label': {'name': LBL}},
                                         {'actor': {'__typename': 'User', 'login': 'tangentstorm'},
                                          'label': {'name': 'fast-track'}}]}}
    add, _, _ = labels.plan({'labels': {'nodes': []}, 'closingIssuesReferences': {'nodes': [issue]}})
    assert add == ['fast-track', LBL]


def test_final_review_holds_never_more_than_two():
    cs = [dict(kind='pr', col=FR, board=4, repo='tangentcode/platform', n=n) for n in (1, 2, 3)]
    assert [f['rule'] for f in sanity._hr_rule(cs)] == ['final-review-over-two']
    assert sanity._hr_rule(cs[:2]) == []


def test_the_status_api_shows_final_review_only_on_a_board_that_has_it(fr):
    keys = [p['key'] for p in status_api.places(board.DEFAULT, [])]
    assert keys.index(FR) == keys.index(ST) + 1 and keys.index(HR) == keys.index(FR) + 1
    t = status_api.transitions(board.DEFAULT)
    assert t['limits'][FR] == t['limits'][HR] == {'target': 2}
    assert any(x['name'] == 'merged' and x['from'] == [FR] and 'manager agent' in x['by'] for x in t['transitions'])
    assert any(x['name'] == 'promote' and x['to'] == FR for x in status_api.transitions(B6)['transitions'])


# -- Codex on PR #197: the no-AI Project 6 merge and the slow path --------------------------------

@pytest.mark.parametrize('where', ['pr', 'issue'])
def test_the_project_6_merge_refuses_a_pr_that_asks_for_the_human(where):
    """The done report and the MERGE-READY comment both reach p6merge.problems(): a human-review
    label on the PR or on an issue it closes stops the merge (only the human merges it)."""
    from tangentswarm import p6merge as M
    from test_p6merge import HEAD, World, full
    pr = full()
    lbl = {'nodes': [{'name': LBL}]}
    if where == 'pr':
        pr['labels'] = lbl
    else:
        pr['closingIssuesReferences']['nodes'][0]['labels'] = lbl
    assert any('human-review label' in p for p in M.problems(pr, HEAD))
    w = World([pr])
    r = w.run()
    assert not r.get('merged') and w.merges() == []
    pr = full()
    pr['labels'] = {'nodes': [{'name': 'fast-track'}]}
    assert M.problems(pr, HEAD) == []  # another label does not stop it
    assert 'labels(first:50){nodes{name}}' in M.FIELDS.split('closingIssuesReferences')[0]
    assert 'labels(first:50){nodes{name}}' in M.FIELDS.split('closingIssuesReferences')[1]


def test_the_slow_path_counts_the_room_of_each_staging_prs_own_column(fr):
    """Final Review is full and Human Review is empty: a human-review Staging PR with no gate
    pass still leaves room (hr_count < HR_TARGET), so once() runs the slow path for it. An
    unlabeled PR in the same board has no room."""
    asks, plain = card(5, ST, labels=[LBL]), card(6, ST)
    full2 = [card(1, FR), card(2, FR)]
    assert P.Promoter._used({FR: full2, ST: [asks]}, {}) == 0
    assert P.Promoter._used({FR: full2, ST: [plain]}, {}) == P.HR_TARGET
    assert P.Promoter._used({FR: full2[:1], ST: [plain]}, {}) == 1
    assert P.Promoter._used({FR: full2, HR: [card(3, HR)], ST: [plain, asks]}, {}) == 1
    assert P.Promoter._used({FR: full2, ST: [asks]}, {5: dict(asks, to=HR)}) == P.HR_TARGET  # moved: none left


def test_the_fast_path_leaves_a_human_review_pr_without_a_gate_pass_with_room(fr, tmp_path, monkeypatch):
    from test_promoted import G
    g = G(tmp_path, details={})
    g['OPT'] = {c: c for c in (FR, HR, ST)}
    (tmp_path / 'hr.log').write_text('')
    monkeypatch.setattr(flow, 'merge_commit', lambda s, a, b, m: f'{a}+{b}')
    c = {FR: [card(1, FR), card(2, FR)], HR: [], ST: [card(5, ST, labels=[LBL])]}
    p = P.Promoter(g=g)
    assert p.fast_path(c, reread=lambda: c) == [] and p.hr_count < P.HR_TARGET
    assert [n for n, _, _ in p.regate()] == [5]
    assert p.fill(c)[2] < P.HR_TARGET  # once() runs the slow path for #5


# -- Codex on PR #197: the pull follows the strict Ready order, and the manager's own account ----

def test_the_human_review_pull_counts_only_labeled_prs_the_strict_order_reaches(fr):
    u = lambda n: card(n, RD)                       # noqa: E731
    h = lambda n: card(n, RD, labels=[LBL])         # noqa: E731
    full = [card(1, FR), card(2, FR)]
    st2 = [card(200, ST), card(201, ST)]
    # Final Review and Staging full; two unlabeled PRs come first: nothing can be pulled
    pl = fill.plan({FR: full, ST: st2, RD: [u(10), u(11), h(12), h(13)]}, hr_target=2, staging_target=2)
    assert pl.pull == 0 and pl.by[HR][2] == 0
    # a labeled PR on top goes straight to Human Review; the unlabeled one behind it waits
    pl = fill.plan({FR: full, ST: st2, RD: [h(10), u(11), h(12)]}, hr_target=2, staging_target=2)
    assert pl.pull == 1 and pl.by[HR][2] == 1
    # one Staging slot: the unlabeled PR takes it, then both labeled PRs reach Human Review
    pl = fill.plan({FR: full, ST: st2[:1], RD: [u(10), h(11), h(12), h(13)]}, hr_target=2, staging_target=2)
    assert pl.pull == 3 and pl.by[HR][2] == 2
    # a labeled pull in flight holds a Human Review slot, not a Staging slot
    pl = fill.plan({FR: full, ST: st2[:1], RD: [h(10), u(11), h(12)]}, {10}, hr_target=2, staging_target=2)
    assert pl.pull == 2 and pl.by[HR][2] == 1


def test_the_manager_agents_own_account_may_send_a_pr_back_from_final_review(fr):
    def move(frm, sender):
        return {'action': 'edited', 'sender': {'login': sender},
                'projects_v2_item': {'content_node_id': 'PR_x', 'project_node_id': board.PROJECT_ID},
                'changes': {'field_value': {'field_node_id': board.STATUS_FIELD, 'from': {'id': board.OPTION[frm]},
                                            'to': {'id': board.OPTION[IP]}}}}
    for who in ('tangentcode-minbot', 'tangentcode-minbot[bot]'):
        assert [a.kind for a in W.classify('projects_v2_item', move(FR, who))] == ['cascade', 'reject']
    assert [a.kind for a in W.classify('projects_v2_item', move(HR, 'tangentcode-minbot'))] == ['skip']  # only the human
    assert [a.kind for a in W.classify('projects_v2_item', move(FR, 'someone-else'))] == ['skip']


def test_the_relay_from_final_review_carries_the_manager_agents_comments():
    from test_webhook import _node_fake
    ex = _node_fake('PullRequest')
    after = '2099-01-01T00:00:00Z'
    ex.pr_full = lambda n: {'commits': {'nodes': [{'commit': {'committedDate': '2026-01-01T00:00:00Z'}}]},
                            'comments': {'nodes': [
                                {'author': {'login': 'tangentcode-minbot'}, 'createdAt': after, 'body': 'fix the test'},
                                {'author': {'login': 'someone'}, 'createdAt': after, 'body': 'noise'}]}}
    ex.run(W.Action('reject', 0, 'x', dict(node='PR_x', board=board.DEFAULT.number, frm=FR)))
    assert 'fix the test' in ex.relays[0][1] and 'noise' not in ex.relays[0][1]
    ex.relays.clear()
    ex.run(W.Action('reject', 0, 'x', dict(node='PR_x', board=board.DEFAULT.number)))
    assert 'fix the test' not in ex.relays[0][1]  # from Human Review: only Michal's comments


# -- Codex on PR #197: a closing issue of another repo still routes the PR -----------------------

def test_route_labels_of_a_closing_issue_in_another_repo_send_the_pr_to_human_review(fr):
    assert board.review_col(card(1, route_labels=[LBL])) == HR
    assert board.review_col(card(2, route_labels=['fast-track'])) == FR


def _pr_node(n, repo, closes):
    return {'number': n, 'state': 'OPEN', 'isDraft': False, 'headRefName': f'b{n}', 'headRefOid': 'h' * 40,
            'mergeable': 'MERGEABLE', 'repository': {'nameWithOwner': repo}, 'milestone': None,
            'labels': {'nodes': []}, 'title': 't', 'body': '', 'updatedAt': '2026-12-01T00:00:00Z',
            '__typename': 'PullRequest',
            'closingIssuesReferences': {'nodes': [{'number': i, 'state': 'OPEN', 'updatedAt': '2026-12-01T00:00:00Z',
                                                   'repository': {'nameWithOwner': r}, 'milestone': None,
                                                   'labels': {'nodes': [{'name': x} for x in ls]}}
                                                  for i, r, ls in closes]}}


def test_project_6_reads_every_closing_issues_labels_for_the_route(fr):
    ts, meth = 'tangentcode/tangentswarm', 'tangentcode/methodology'
    node = _pr_node(30, ts, [(5, meth, [LBL]), (6, ts, ['fast-track'])])
    page = {'organization': {'projectV2': {'items': {'pageInfo': {'hasNextPage': False, 'endCursor': None},
            'nodes': [{'id': 'I30', 'fieldValueByName': {'optionId': B6.option[RD]}, 'content': node}]}}}}
    (p,) = boards.open_prs(lambda q, **v: page, B6)[RD]
    assert p['closes'] == [6] and p['labels'] == ['fast-track']  # the pick order: this repo only
    assert board.review_col(p, B6) == HR


def test_project_4_cards_carry_every_closing_issues_labels_for_the_route(fr):
    from tangentswarm import boardcache
    c = _pr_node(40, 'tangentcode/platform', [(7, 'tangentcode/other', [LBL]), (8, 'tangentcode/platform', [])])
    assert boardcache.pr_labels(c) == [] and boardcache.route_labels(c) == [LBL]
    assert board.review_col(dict(card(40), route_labels=boardcache.route_labels(c))) == HR


def test_the_project_4_readers_put_the_route_labels_on_each_card(fr, monkeypatch):
    from tangentswarm import boardcache, tick
    c = _pr_node(40, 'tangentcode/platform', [(7, 'tangentcode/other', [LBL])])
    it = {'id': 'I40', 'fieldValueByName': {'optionId': board.OPTION[ST]}}
    monkeypatch.setattr(boardcache, 'snapshot', lambda *a, **k: {})
    monkeypatch.setattr(boardcache, 'open_prs', lambda snap: [(it, c)])
    monkeypatch.setattr(boardcache, 'open_issues', lambda snap: [])
    cols, _ = P.read_board(lambda q, **v: None)
    assert board.review_col(cols[ST][0]) == HR
    prs = tick.board_prs_open({'gql': None, 'PARKED': set()})
    assert board.review_col(prs[40]) == HR
