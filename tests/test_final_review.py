"""tangentswarm #191 (methodology #177): a Final Review column next to Human Review. A PR with
the human-review label (on it or on an issue it closes) goes to Human Review; every other PR
goes to Final Review, where the manager agent of the board approves and merges it. The two
columns have separate slots with the same cap. Michal on PR #197 (2026-12-04 7:23 PM ET):
Staging and its pulls only feed Human Review; a Final Review PR moves from Ready straight into
Final Review and is never pre-merged into work. A board with no Final Review option id in the
config sends every PR to Human Review, as before. No network: fakes only."""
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


def test_the_plan_fills_final_review_from_ready_and_human_review_from_staging(fr):
    st = [card(201, ST, labels=[LBL])]
    pl = fill.plan(cols(0, 0, st, [card(300, RD), card(301, RD), card(302, RD)]), hr_target=2, staging_target=2)
    assert pl.by == {FR: (0, 2, 0), HR: (0, 1, 1)} and pl.promote == 3
    # a Final Review PR left in Staging from before the rule still moves up first
    pl = fill.plan(cols(1, 0, [card(200, ST)], [card(300, RD)]), hr_target=2, staging_target=2)
    assert pl.by[FR] == (1, 1, 0)
    pl = fill.plan(cols(2, 0, st, [card(300, RD)]), hr_target=2, staging_target=2)
    assert pl.by[FR] == (2, 0, 0) and pl.by[HR] == (0, 1, 1) and pl.promote == 1


def test_an_empty_final_review_never_asks_for_a_pull(fr):
    # nothing asks for the human: no pull at all, the Ready PRs go straight to Final Review
    pl = fill.plan(cols(0, 0, (), [card(300, RD), card(301, RD)]), hr_target=2, staging_target=2)
    assert (pl.promote, pl.direct, pl.pull) == (2, 2, 0)
    pl = fill.plan(cols(0, 0, (), [card(300, RD), card(301, RD, labels=[LBL])]), hr_target=2, staging_target=2)
    assert pl.by[HR] == (0, 0, 2) and pl.by[FR] == (0, 1, 0) and pl.pull == 1


def test_staging_never_grows_past_its_target_for_final_review(fr):
    """Codex on PR #197 (fill.py:86): Final Review empty, Human Review full, labeled PRs on top
    of Ready. The pull fills only the Staging gap; Final Review slots never fund a pull."""
    h = lambda n: card(n, RD, labels=[LBL])         # noqa: E731
    rd = [h(10), h(11), h(12), card(13, RD)]
    pl = fill.plan(cols(0, 2, [card(20, ST, labels=[LBL]), card(21, ST, labels=[LBL])], rd), hr_target=2,
                   staging_target=2)
    assert pl.pull == 0 and pl.by[FR] == (0, 1, 0)
    pl = fill.plan(cols(0, 2, [card(20, ST, labels=[LBL])], rd), hr_target=2, staging_target=2)
    assert pl.pull == 1
    pl = fill.plan(cols(0, 2, [], rd), hr_target=2, staging_target=2)
    assert pl.pull == 2
    # a Final Review PR left in Staging does not take a Staging slot from a human-review PR
    pl = fill.plan(cols(2, 2, [card(22, ST), card(23, ST)], rd), hr_target=2, staging_target=2)
    assert pl.pull == 2


def test_the_pull_takes_only_human_review_prs_and_never_more_than_ready_has(fr):
    u = lambda n: card(n, RD)                       # noqa: E731
    h = lambda n: card(n, RD, labels=[LBL])         # noqa: E731
    pl = fill.plan(cols(2, 0, (), [u(10), u(11), h(12)]), hr_target=2, staging_target=2)
    assert pl.pull == 1  # the unlabeled PRs on top never stall it: only #12 is pulled
    assert fill.top(cols(2, 0, (), [u(10), u(11), h(12)]))['number'] == 12
    assert fill.top(cols(0, 0, (), [u(10)])) is None
    pl = fill.plan(cols(0, 0, (), [h(12), h(13)]), {12}, hr_target=2, staging_target=2)
    assert pl.pull == 1  # #12 is in a pull: it counts in flight, #13 is the one left


def test_to_final_takes_unlabeled_ready_prs_in_the_pick_order(fr):
    rd = [card(12, RD), card(10, RD, labels=[LBL]), card(11, RD), dict(card(9, RD), draft=True), card(13, RD)]
    assert [p['number'] for p in fill.to_final(cols(0, 0, (), rd), hr_target=2)] == [11, 12]
    assert [p['number'] for p in fill.to_final(cols(1, 0, (), rd), hr_target=2)] == [11]
    assert fill.to_final(cols(2, 0, (), rd), hr_target=2) == []
    assert [p['number'] for p in fill.to_final(cols(0, 0, (), rd), {11}, hr_target=2)] == [12, 13]  # #11 in a pull


def test_to_final_is_off_on_a_board_without_final_review():
    assert fill.to_final(cols(0, 0, (), [card(11, RD)]), hr_target=2) == []
    pl = fill.plan(cols(0, 0, (), [card(11, RD)]), hr_target=2, staging_target=2)
    assert (pl.promote, pl.direct, pl.pull) == (0, 2, 4)  # as before #191


def test_landing_never_puts_a_final_review_pr_in_staging(fr):
    plain, asks = card(7, RD), card(8, RD, labels=[LBL])
    assert fill.landing(cols(), hr_target=2, pr=plain) == FR
    assert fill.landing(cols(2), hr_target=2, pr=plain) == RD   # Final Review full: it stays in Ready
    assert fill.landing(cols(), hr_target=2, pr=asks) == HR
    assert fill.landing(cols(2), hr_target=2, pr=asks) == HR      # separate slots
    assert fill.landing(cols(0, 2), hr_target=2, pr=asks) == ST
    assert fill.landing(cols(0, 1, [card(9, ST, labels=[LBL])]), hr_target=2, pr=asks) == ST  # a Staging PR is ahead
    assert fill.landing(cols(0, 1, [card(9, ST)]), hr_target=2, pr=asks) == HR  # one for Final Review is not


def test_a_pulled_pr_lands_in_final_review_or_human_review_by_its_label(fr, monkeypatch):
    from test_refill import TEMPLATE_BODY, G, Scratch, make, pull, ready_card
    monkeypatch.setattr(flow, 'HR_TARGET', 2)
    g = G(files=('docs/x.md',), body=TEMPLATE_BODY)
    g['OPT'] = dict(g['OPT'], **{FR: 'z'})
    f = make(g)
    prs = {7: ready_card(7), 8: dict(ready_card(8), labels=[LBL]), 9: ready_card(9)}
    for n in (7, 8, 9):
        f.advance(pull(n), prs, scratch=Scratch())
    assert g.moves == [('I7', FR), ('I8', HR), ('I9', FR)]  # #7 and #9: pulls from before PR #197's rule
    assert f.did[0] == 'did: #7 Ready -> Final Review (pre-merged tip in work; no gate re-run)'


def test_a_final_review_pull_from_before_the_rule_stays_in_ready_when_the_column_is_full(fr, monkeypatch):
    from test_refill import TEMPLATE_BODY, G, Scratch, make, pull, ready_card
    monkeypatch.setattr(flow, 'HR_TARGET', 2)
    g = G(files=('docs/x.md',), body=TEMPLATE_BODY)
    g['OPT'] = dict(g['OPT'], **{FR: 'z'})
    f = make(g)
    prs = {7: ready_card(7), 1: dict(ready_card(1), col=FR), 2: dict(ready_card(2), col=FR)}
    f.advance(pull(7), prs, scratch=Scratch())
    assert g.moves == [] and 7 not in flow.pulled_prs()
    assert any('#7 has no human-review label and Final Review is full: it stays in Ready' in n for n in f.notes)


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


def test_the_fast_path_moves_unlabeled_ready_prs_straight_into_final_review(fr, gated, monkeypatch):
    monkeypatch.setattr(flow, 'pulled_prs', lambda: {12})
    c = {FR: [card(1, FR)], HR: [], ST: [card(6, ST, labels=[LBL])],
         RD: [card(12, RD), card(11, RD, labels=[LBL]), card(13, RD), card(14, RD)]}
    p = P.Promoter(g=gated)
    assert p.fast_path(c, reread=lambda: c) == [6, 13]  # #12 is in a pull; #11 asks for the human
    assert gated.moves == [('I6', HR), ('I13', FR)]
    assert P.needs_promotion({FR: [], RD: [card(13, RD)]})
    assert not P.needs_promotion({FR: [], RD: [card(11, RD, labels=[LBL])]})
    assert not P.needs_promotion({FR: [card(1, FR), card(2, FR)], RD: [card(13, RD)]})


def test_confirm_sends_a_new_head_to_auto_review_and_a_draft_back_to_ready(fr, gated):
    """Codex on PR #197: Ready vouches only for the head that passed its checks."""
    gated['OPT'] = dict(gated['OPT'], **{RD: RD, board.AUTO_REVIEW: board.AUTO_REVIEW})
    p = P.Promoter(g=gated)
    gated['gql'] = lambda q, **v: {'repository': {'p13': {'number': 13, 'state': 'OPEN', 'isDraft': False,
                                                          'headRefOid': 'f' * 40}}}
    assert p.confirm({13: dict(card(13, RD), to=FR, frm=RD)}) == [13]
    assert gated.moves[-1] == ('I13', board.AUTO_REVIEW)
    gated['gql'] = lambda q, **v: {'repository': {'p13': {'number': 13, 'state': 'OPEN', 'isDraft': True,
                                                          'headRefOid': card(13)['head']}}}
    assert p.confirm({13: dict(card(13, RD), to=FR, frm=RD)}) == [13]
    assert gated.moves[-1] == ('I13', RD)  # same head: Ready still vouches for it; to_final skips drafts
    # the Staging path is unchanged: a new head goes back to Staging, where head_check guards it
    gated['gql'] = lambda q, **v: {'repository': {'p5': {'number': 5, 'state': 'OPEN', 'isDraft': False,
                                                         'headRefOid': 'f' * 40}}}
    assert p.confirm({5: dict(card(5, ST), to=FR)}) == [5] and gated.moves[-1] == ('I5', ST)


def test_the_fast_path_moves_only_the_head_that_entered_ready(fr, gated, monkeypatch):
    from tangentswarm import moves
    monkeypatch.setattr(flow, 'pulled_prs', lambda: set())
    moves.log_move(13, 'Auto Review', 'Ready', card(13)['head'], note='MinBot pass')
    moves.log_move(14, 'Auto Review', 'Ready', 'e' * 40, note='MinBot pass')  # #14 got a push since
    c = {FR: [], HR: [], ST: [], RD: [card(13, RD), card(14, RD), card(15, RD)]}
    assert P.Promoter(g=gated).fast_path(c, reread=lambda: c) == [13, 15]  # #15: no log line (a hand move)
    assert gated.moves == [('I13', FR), ('I15', FR)]


def test_ready_heads_reads_the_last_move_into_ready(tmp_path):
    from tangentswarm import moves
    log = tmp_path / 'm.log'
    moves.log_move(7, 'Auto Review', 'Ready', 'a' * 40, log=log)
    moves.log_move(7, 'Ready', 'Final Review', 'a' * 40, log=log)
    moves.log_move(7, 'In Progress', 'Ready', 'b' * 40, log=log)
    moves.log_move(8, 'Ready', 'Staging', 'c' * 40, log=log)
    assert moves.ready_heads(log) == {7: 'b' * 8}
    assert moves.ready_heads(tmp_path / 'none.log') == {}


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
    # Michal on PR #197: on Project 4 a Final Review PR also comes from Ready, never from Staging
    assert [x['from'] for x in t['transitions'] if x['name'] == 'promote' and x['to'] == FR] == [[RD]]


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

def test_the_human_review_pull_counts_only_labeled_prs(fr):
    u = lambda n: card(n, RD)                       # noqa: E731
    h = lambda n: card(n, RD, labels=[LBL])         # noqa: E731
    full = [card(1, FR), card(2, FR)]
    st2 = [card(200, ST, labels=[LBL]), card(201, ST, labels=[LBL])]
    # Staging full, Human Review gets both: two labeled PRs behind unlabeled ones are reached
    pl = fill.plan({FR: full, ST: st2, RD: [u(10), u(11), h(12), h(13)]}, hr_target=2, staging_target=2)
    assert pl.by[HR] == (0, 2, 0) and pl.pull == 2
    # a labeled pull in flight holds a slot
    pl = fill.plan({FR: full, ST: st2[:1], RD: [h(10), u(11), h(12)]}, {10}, hr_target=2, staging_target=2)
    assert pl.pull == 1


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


# -- Michal on PR #197: work is main + Human Review + Staging, refreshed after every merge -----

def test_future_main_has_human_review_and_staging_but_not_final_review(fr, monkeypatch):
    from test_refill import G, make
    f = make(G())
    monkeypatch.setattr(flow.Flow, 'sha_of', staticmethod(lambda scratch, ref: 'M' * 40))
    monkeypatch.setattr(flow.Flow, 'have', lambda self, scratch, *shas, branch=None: False)
    monkeypatch.setattr(flow.Flow, 'pulls_in_flight', lambda self: [])

    class S:
        main = 'M' * 40

        def ensure_main(self):
            pass
    c = {FR: [card(1, FR)], HR: [card(2, HR, labels=[LBL])], ST: [card(3, ST, labels=[LBL])]}
    key, fm, why = f.future_main(S(), c)
    assert fm is None and '#2@' in key and '#3@' in key and '#1@' not in key


def test_refresh_work_pushes_future_main_when_work_lacks_main(monkeypatch):
    from test_refill import G, make
    f = make(G())
    f.g['origin_url'] = lambda: 'origin'
    pushed = []

    class S:
        main = 'M' * 40

        def ensure_main(self):
            pass
    monkeypatch.setattr(flow.Flow, 'sha_of', staticmethod(lambda scratch, ref: ref))
    monkeypatch.setattr(flow.Flow, 'fetch_work', lambda self, scratch: 'W' * 40)
    monkeypatch.setattr(flow.Flow, 'future_main', lambda self, scratch, c: ('key', 'F' * 40, None))
    monkeypatch.setattr(flow.Flow, 'work_commit', lambda self, scratch, work, tree, tips, msg: f'{work[0]}{tree[0]}' * 20)
    monkeypatch.setattr(flow.Flow, 'pushed_work', lambda self, sha, what: pushed.append((sha, what)))
    monkeypatch.setattr(flow, 'git', lambda scratch, *a, **k: pushed.append(a))
    monkeypatch.setattr(flow.Flow, 'ancestor', staticmethod(lambda scratch, a, b: True))
    assert f.refresh_work({}, S()) is None and pushed == []  # work already has main: nothing to do
    monkeypatch.setattr(flow.Flow, 'ancestor', staticmethod(lambda scratch, a, b: False))
    assert f.refresh_work({}, S()) == 'WF' * 20
    assert pushed[0][0] == 'push' and pushed[0][-1] == 'WF' * 20 + ':refs/heads/work'
    assert pushed[1] == ('WF' * 20, 'main MMMMMMMM')
    monkeypatch.setattr(flow.Flow, 'future_main', lambda self, scratch, c: ('key', None, '#3 conflicts'))
    assert f.refresh_work({}, S()) is None and 'future main cannot be built (#3 conflicts)' in f.notes[-1]


def test_the_cascade_refreshes_work_in_every_pass(monkeypatch, tmp_path):
    import test_advance as TA
    calls, orig = [], TA.merge_fakes

    def fakes(mp, *a):
        orig(mp, *a)
        mp.setattr(flow.Flow, 'refresh_work', lambda self, c, scratch: calls.append('refresh'))
    monkeypatch.setattr(TA, 'merge_fakes', fakes)
    TA.cascade(monkeypatch, tmp_path, {RD: [TA.pr(n, RD) for n in (6, 7)]}, TA.CascadeGate())
    assert calls == ['refresh']
    calls.clear()  # the top Ready PR conflicts with main: the fill waits, the refresh still runs
    TA.cascade(monkeypatch, tmp_path, {RD: [TA.pr(n, RD) for n in (6, 7)]}, TA.CascadeGate(), main_dirty={6})
    assert calls == ['refresh']


def test_a_failed_refresh_does_not_stop_the_cascade():
    from tangentswarm import advance as A
    c, lines = A.Cascade.__new__(A.Cascade), []
    c.out, c._seen = lines.append, [0, 0]

    class F:
        did, notes = [], []

        def refresh_work(self, cols, scratch):
            raise RuntimeError('push refused')
    c.f = F()
    c.refresh({}, None)
    assert lines == ['refresh: work not refreshed: RuntimeError: push refused']


def test_no_stall_notice_when_no_ready_pr_asks_for_the_human(fr, monkeypatch, tmp_path):
    from tangentswarm import advance as A, stall
    monkeypatch.setattr(flow, 'STATE', tmp_path / 'pull.json')
    sent = []
    monkeypatch.setattr(stall, 'notify', lambda text, key, pr=None: sent.append(text) or 'sent')
    monkeypatch.setattr(stall, 'clear', lambda: sent.append('clear'))
    c = A.Cascade.__new__(A.Cascade)
    c.dry, c.out = False, lambda line: None
    assert c.stall({FR: [], HR: [], ST: [], RD: [card(10, RD)]}) is None and sent == ['clear']


def test_a_full_final_review_does_not_hide_a_stalled_human_review_promote(fr, monkeypatch):
    from test_watchdog import T0, Rig, _snap, snap_node
    from tangentswarm import watchdog as WD
    monkeypatch.setattr(WD, 'PROMOTE_GRACE', 0)
    r = Rig([snap_node(1, FR), snap_node(2, FR), snap_node(5, ST)])
    r.w.promoter = type('P', (), {'left': [(5, 'h', 'is a draft')], 'g': r.w.g})()
    r.w.promote_pass(_snap(r), T0)
    assert len(r.alerts) == 1 and r.alerts[0][1] == 'promote-stall:5'
