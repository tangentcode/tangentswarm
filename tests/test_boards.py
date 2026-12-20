"""tangentswarm #45 (Michal 2026-11-15 7:20 PM ET): the same flow on Project 6 with the
tangentswarm and methodology repos (no staging site)."""
import json

from tangentswarm import board, boardflow, boards, webhook as W
from test_webhook import Fake, codex_pr

TS = 'tangentcode/tangentswarm'
B6 = next(b for b in board.BOARDS if b.number == 6)


def test_the_boards_come_from_config():
    assert board.DEFAULT.number == 4 and board.DEFAULT.repos == ('tangentcode/platform',) and board.DEFAULT.staging
    assert B6.repos == (TS, 'tangentcode/methodology', 'tangentcode/minbot') and not B6.staging
    assert board.for_repo(TS) is B6 and board.for_repo('tangentcode/other') is None
    assert board.for_project(B6.id) is B6 and board.column({'optionId': B6.option[board.READY]}) == board.READY
    calls = []
    board.move_card({}, 'I9', board.HUMAN_REVIEW, calls.append, n=None, b=B6)
    assert calls == [['gh', 'project', 'item-edit', '--id', 'I9', '--project-id', B6.id, '--field-id',
                      B6.status_field, '--single-select-option-id', B6.option[board.HUMAN_REVIEW]]]


def test_a_tangentswarm_event_runs_the_same_rules_with_its_repo():
    p = {'action': 'opened', 'repository': {'full_name': TS}, 'pull_request': {'number': 47, 'draft': True,
                                                                              'base': {'ref': 'main'}}}
    (a,) = W.classify('pull_request', p)
    assert a.kind == 'card' and a.args['repo'] == TS


class Fake6(Fake):
    def card(self, n):
        return ('ITEM6', self.col)


def test_another_repo_queues_its_own_minbot_check_and_board_promote_and_wakes_for_a_relay():
    ex = Fake6(col=board.AUTO_REVIEW, full=codex_pr(clean=True))
    ex.run(W.Action('codex', 47, args={'repo': TS}))
    assert ex.queued == [['--minbot', '47', '--repo', TS], ['--promote-board', '6']] and ex.cascades == []
    ex = Fake6(col=board.AUTO_REVIEW, full=codex_pr(findings=True))
    ex.give = None
    ex.run(W.Action('codex', 47, args={'repo': TS}))
    # tangentswarm #99: no live worker: one log line, no wake
    assert ex.relays == [] and ex.calls == [] and ex.wakes == []
    assert any(d.startswith(f'{TS}#47: Codex findings') and 'logged only' in d for d in ex.done)


def test_a_project_6_card_move_carries_its_board():
    p = {'action': 'edited', 'sender': {'login': 'tangentstorm'},
         'projects_v2_item': {'content_node_id': 'PR_x', 'project_node_id': B6.id},
         'changes': {'field_value': {'field_node_id': B6.status_field, 'from': {'id': B6.option[board.HUMAN_REVIEW]},
                                     'to': {'id': B6.option[board.DONE]}}}}
    a, dl = W.classify('projects_v2_item', p)  # tangentswarm #787: then the Done labels
    assert a.kind == 'cascade' and a.args['board'] == 6
    assert dl.kind == 'done_labels' and dl.args['board'] == 6


import pytest


@pytest.fixture
def clean_now(monkeypatch):
    """promote() re-reads each candidate: by default the same head, base main, Codex clean."""
    from tangentswarm import advance as A
    monkeypatch.setattr(A, 'codex_details', lambda gql, n, repo=None: dict(
        codex_pr('h' * 40, clean=True), isDraft=False, mergeable='MERGEABLE', body='', baseRefName='main'))
    monkeypatch.setattr(A, 'check_runs', lambda h, repo=None: [{'name': 't', 'status': 'completed',
                                                               'conclusion': 'success'}])


class Adv:
    def __init__(self, cols, dry=False):
        self.dry, self.lines, self.moves, self.minbots = dry, [], [], []
        self.g = {'gql': lambda q, **v: None}
        self.cols = cols

    def out(self, line):
        self.lines.append(line)

    def minbot(self, *a):
        self.minbots.append(a)


def cols_pr_item(cols, repo, n):
    """boards.pr_item over a {column: [card]} dict (tangentswarm #558: the --minbot event reads
    the one card of its PR, not the board)."""
    return next(((c, p) for c, ps in cols.items() for p in ps if p['number'] == n and p['repo'] == repo),
                (None, None))


def pr(n, **kw):
    kw.setdefault('mergeable', 'MERGEABLE')
    return dict(number=n, repo=TS, head='h' * 40, item=f'I{n}', draft=False, closes=[], **kw)


def test_minbot_repo_passes_a_clean_pr_without_the_label_to_ready(monkeypatch):
    from tangentswarm import advance as A
    cols = {board.AUTO_REVIEW: [pr(47)]}
    adv = Adv(cols)
    monkeypatch.setattr(boards, 'open_prs', lambda gql, b: adv.cols)
    monkeypatch.setattr(boards, 'pr_item', lambda gql, b, repo, n: cols_pr_item(adv.cols, repo, n))
    head = 'h' * 40
    d = dict(codex_pr(head, clean=True), isDraft=False, mergeable='MERGEABLE', body='', baseRefName='main')
    monkeypatch.setattr(A, 'codex_details', lambda gql, n, repo=None: d)
    monkeypatch.setattr(A, 'check_runs', lambda h, repo=None: [{'name': 'tests', 'status': 'completed',
                                                               'conclusion': 'success'}])
    moved = []
    monkeypatch.setattr(board, 'move_card', lambda g, item, col, sh=None, n=None, b=None, frm=None: moved.append((item, col)))
    assert boardflow.minbot_repo(adv, 47, TS)
    assert adv.minbots == [] and moved[0] == ('I47', board.READY)  # no pass comment (tangentswarm #154)
    from tangentswarm import readywake  # tangentswarm #208: the cascade's backup wake, same args as the webhook's
    assert readywake.CALLS == [['6', TS, '47', head]]
    from tangentswarm import readymerge  # tangentswarm #212: no staging site: this pass is the Staging step
    assert {k: readymerge.staged(TS, 47)[k] for k in ('head', 'to')} == {'head': 'h' * 40, 'to': board.READY}
    d['mergeable'] = 'CONFLICTING'
    assert not boardflow.minbot_repo(adv, 47, TS) and 'conflicts with main' in adv.lines[-1]
    d['mergeable'] = 'UNKNOWN'  # Codex on PR #47: not confirmed is not a pass
    assert not boardflow.minbot_repo(adv, 47, TS) and 'not confirmed' in adv.lines[-1]


def test_every_read_and_cleanup_of_another_repo_uses_that_repo(monkeypatch):
    """Codex on PR #47: do_codex read the same-number platform PR; a tangentswarm close
    cleared a platform PR's launch records."""
    from tangentswarm import advance, slots
    seen = []
    real = advance.codex_details
    monkeypatch.setattr(advance, 'codex_details', lambda gql, n, repo=None: seen.append(repo) or real(gql, n, repo))
    ex = Fake6(col=board.AUTO_REVIEW, full=codex_pr(clean=True))
    ex.run(W.Action('codex', 47, args={'repo': TS}))
    assert seen and set(seen) == {TS}
    slots.unstarted_add(47, branch='platform-47', brief='', issue=1)
    Fake6(col=board.IN_PROGRESS).run(W.Action('closed', 47, args={'repo': TS}))
    assert '47' in slots.load()['unstarted']


def test_same_number_ci_failures_in_two_repos_both_wake(monkeypatch):
    """Codex on PR #47: the wake key had no repo, so the second repo's handoff was lost."""
    from tangentswarm import advance as A
    monkeypatch.setattr(A, 'check_runs', lambda h, repo=None: [{'name': 't', 'status': 'completed',
                                                               'conclusion': 'failure'}])
    wakes = []
    for repo in (TS, 'tangentcode/methodology'):
        ex = Fake6(col=board.AUTO_REVIEW, full=codex_pr('c' * 40))
        ex.give, ex.wake_post = None, wakes.append
        ex.run(W.Action('ci', 47, args={'repo': repo, 'sha': 'c' * 40}))
    keys = [k for k in W._seen()['wake'] if k.startswith('tangentcode/')]
    assert sorted(k.split(':')[0] for k in keys) == ['tangentcode/methodology', TS]  # both kept, none deduped
    assert wakes[0]['why'].startswith(TS + ':')


def test_same_number_codex_findings_in_two_repos_are_both_logged():
    """tangentswarm #99: the no-wake log key names the repo too, so neither is deduped."""
    done = []
    for repo in (TS, 'tangentcode/methodology'):
        ex = Fake6(col=board.AUTO_REVIEW, full=codex_pr(findings=True))
        ex.give = None
        ex.run(W.Action('codex', 47, args={'repo': repo}))
        done += [d for d in ex.done if 'logged only' in d]
        assert ex.wakes == []
    assert [d.split('#')[0] for d in done] == [TS, 'tangentcode/methodology']


def test_a_busy_lock_requeues_the_repo_and_board_arguments(monkeypatch, tmp_path):
    """Codex on PR #47: a requeue lost --repo and --promote-board."""
    from tangentswarm import advance as A, gatelock

    class Busy:
        def __init__(self, name):
            pass

        def __enter__(self):
            raise gatelock.Busy('held by hr-gate')

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(gatelock, 'gate_lock', Busy)
    monkeypatch.setattr(A, 'Advance', lambda **k: None)
    queued = []
    monkeypatch.setattr(A, 'queue_self', lambda args=(), qdir=None: queued.append(list(args)) or 'queued')
    A.main(['--minbot', '47', '--repo', TS])
    A.main(['--promote-board', '6'])
    assert queued == [['--minbot', '47', '--repo', TS], ['--promote-board', '6']]


# --- tangentswarm #210: the label routes finished work; Human Review has no cap -------------

def gate_cols(monkeypatch, cols, det=None, runs='success'):
    """An Adv over cols, with every PR read clean at head h... unless det overrides it."""
    from tangentswarm import advance as A
    adv = Adv(cols)
    monkeypatch.setattr(boards, 'open_prs', lambda gql, b: adv.cols)
    monkeypatch.setattr(boards, 'pr_item', lambda gql, b, repo, n: cols_pr_item(adv.cols, repo, n))
    monkeypatch.setattr(boards, 'item_card', lambda gql, b, item: next(
        ((c, p) for c, ps in adv.cols.items() for p in ps if p['item'] == item), (None, None)))
    monkeypatch.setattr(A, 'codex_details', lambda gql, n, repo=None: (det or {}).get(n) or dict(
        codex_pr('h' * 40, clean=True), isDraft=False, mergeable='MERGEABLE', body='', baseRefName='main'))
    monkeypatch.setattr(A, 'check_runs', lambda h, repo=None: [{'name': 't', 'status': 'completed',
                                                               'conclusion': runs}])
    moved = []
    monkeypatch.setattr(board, 'move_card', lambda g, item, col, sh=None, n=None, b=None, frm=None:
                        moved.append((item, frm, col)))
    return adv, moved


def test_a_labeled_pr_goes_from_auto_review_to_human_review_and_wakes_nobody(monkeypatch):
    from tangentswarm import readywake
    adv, moved = gate_cols(monkeypatch, {board.AUTO_REVIEW: [pr(47, labels=['human-review'])]})
    assert boardflow.minbot_repo(adv, 47, TS)
    assert moved == [('I47', board.AUTO_REVIEW, board.HUMAN_REVIEW)]
    assert readywake.CALLS == [] and 'Auto Review -> Human Review' in adv.lines[-1]
    from tangentswarm import readymerge  # tangentswarm #212: its merge will need Michal's move
    assert readymerge.staged(TS, 47)['to'] == board.HUMAN_REVIEW


def test_the_label_on_an_issue_the_pr_closes_counts(monkeypatch):
    """Michal 3:18 PM ET: "If the issue has the label and the PR does not, treat the PR as tagged"."""
    card = dict(pr(47, labels=[]), closes=[dict(number=9, labels=['human-review'])])
    adv, moved = gate_cols(monkeypatch, {board.AUTO_REVIEW: [card]})
    assert boardflow.minbot_repo(adv, 47, TS) and moved[0][2] == board.HUMAN_REVIEW


def test_human_review_has_no_cap(monkeypatch):
    hr = [pr(n, labels=['human-review']) for n in (1, 2, 3, 4)]
    ar = [pr(n, labels=['human-review']) for n in (40, 41, 42)]
    adv, moved = gate_cols(monkeypatch, {board.HUMAN_REVIEW: hr, board.AUTO_REVIEW: ar})
    assert boardflow.board_pass(adv, B6) == [40, 41, 42]
    assert [m[2] for m in moved] == [board.HUMAN_REVIEW] * 3


def test_the_board_pass_never_moves_ready_to_human_review(monkeypatch):
    """The old promote filled Human Review to two from Ready. Nothing does that now: a Ready
    PR waits for the owner bot's merge, and a Human Review PR waits for Michal."""
    cols = {board.HUMAN_REVIEW: [], board.READY: [pr(30), pr(31, labels=['human-review'])]}
    adv, moved = gate_cols(monkeypatch, cols)
    assert boardflow.board_pass(adv, B6) == [] and moved == []
    assert not hasattr(boardflow, 'promote') and not hasattr(boardflow, 'HR_TARGET')
    queued = []

    class Args:
        promote_board, board_pass, minbot, repo = 6, False, None, None
    monkeypatch.setattr(boardflow, 'board_pass', lambda a, b: queued.append(b.number) or [])
    assert boardflow.main(Args, adv) == 0 and queued == [6]  # --promote-board runs the board pass


def test_a_staging_board_gets_no_board_pass(monkeypatch):
    adv, moved = gate_cols(monkeypatch, {board.AUTO_REVIEW: [pr(47)]})
    assert boardflow.board_pass(adv, board.DEFAULT) == [] and moved == []


def test_a_board_pass_retries_unknown_mergeability(monkeypatch):
    """Codex on PR #47: a check that met UNKNOWN had no retry; the daemon queues a board pass
    every BOARD_EVERY s, and the pass checks Auto Review again."""
    from tangentswarm import gatelock, promoted as P
    queued = []
    monkeypatch.setattr(gatelock, 'enqueue', lambda argv, by='', qdir=None: queued.append(argv[1:]))
    monkeypatch.setattr(P, 'BOARD_EVERY', 300)
    p = P.Promoter.__new__(P.Promoter)
    assert p.board_passes(now=1000) == [6] and queued == [['--promote-board', '6', '--board-pass']]
    assert p.board_passes(now=1000 + 10) == []  # not again before BOARD_EVERY
    det = {47: dict(codex_pr('h' * 40, clean=True), isDraft=False, mergeable='UNKNOWN', body='', baseRefName='main')}
    adv, moved = gate_cols(monkeypatch, {board.AUTO_REVIEW: [pr(47)]}, det)
    assert boardflow.board_pass(adv, B6) == [] and moved == [] and 'not confirmed' in adv.lines[-1]
    det.clear()
    assert boardflow.board_pass(adv, B6) == [47] and moved == [('I47', board.AUTO_REVIEW, board.READY)]


# --- tangentswarm #332: one board read per board pass ------------------------------------

def _node(n, col, labels=(), repo=TS, state='OPEN'):
    return {'id': f'I{n}', 'fieldValueByName': {'optionId': B6.option[col]},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': state, 'isDraft': False,
                        'headRefName': f'b{n}', 'headRefOid': 'h' * 40, 'mergeable': 'MERGEABLE',
                        'repository': {'nameWithOwner': repo}, 'milestone': None,
                        'labels': {'nodes': [{'name': x} for x in labels]},
                        'closingIssuesReferences': {'nodes': []}}}


class BoardGql:
    """A fake GraphQL board of two pages. It counts full-board page reads and one-card reads.
    later: {item id: node} that a one-card read returns instead (the card changed after the
    board read)."""
    def __init__(self, nodes, later=None):
        self.nodes, self.later, self.pages, self.items, self.prs = nodes, later or {}, 0, [], []
        self.batches = []  # tangentswarm #568: the item ids of each one-query read of a pass's cards

    def __call__(self, q, **v):
        from boardfake import item_batch_answer
        got = item_batch_answer(q, v, lambda i: self.later.get(i, next((x for x in self.nodes if x['id'] == i), None)))
        if got is not None:
            self.batches.append([v[f'i{k}'] for k in range(len(v))])
            return got
        if q == boards.ITEM_Q:
            self.items.append(v['id'])
            node = self.later.get(v['id'], next((x for x in self.nodes if x['id'] == v['id']), None))
            return {'node': node}
        if q == boards.PR_ITEM_Q:  # tangentswarm #558: the one card of a PR, read from the PR
            from boardfake import pr_item_answer
            self.prs.append((f"{v['owner']}/{v['name']}", v['n']))
            return pr_item_answer(self.nodes, v, B6)
        assert q == boards.ITEMS_Q
        self.pages += 1
        half = len(self.nodes) // 2
        first = v['c'] is None
        page = self.nodes[:half] if first else self.nodes[half:]
        return {'organization': {'projectV2': {'items': {
            'nodes': page, 'pageInfo': {'hasNextPage': first, 'endCursor': 'p2' if first else None}}}}}


def real_board(monkeypatch, gql):
    """gate_cols with the real boards.open_prs and boards.item_card over gql."""
    adv, moved = gate_cols(monkeypatch, {})
    monkeypatch.setattr(boards, 'open_prs', REAL_OPEN_PRS)
    monkeypatch.setattr(boards, 'item_card', REAL_ITEM_CARD)
    monkeypatch.setattr(boards, 'pr_item', REAL_PR_ITEM)
    adv.g = {'gql': gql}
    return adv, moved


REAL_OPEN_PRS, REAL_ITEM_CARD, REAL_PR_ITEM = boards.open_prs, boards.item_card, boards.pr_item


def test_a_board_pass_reads_the_board_once(monkeypatch):
    """gql.log 2026-12-07: each Auto Review PR's check read all ~6 pages of Project 6 again."""
    nodes = [_node(n, board.AUTO_REVIEW) for n in (40, 41, 42, 43)] + [_node(9, board.READY)]
    gql = BoardGql(nodes)
    adv, moved = real_board(monkeypatch, gql)
    assert boardflow.board_pass(adv, B6) == [40, 41, 42, 43]
    assert gql.pages == 2  # one full read: its two pages, no more
    assert gql.items == ['I40', 'I41', 'I42', 'I43']  # each move re-read only its own card
    assert [m[0] for m in moved] == ['I40', 'I41', 'I42', 'I43']


def test_the_event_check_finds_its_card_with_no_board_read(monkeypatch):
    """tangentswarm #558: the --minbot N event read the whole board to find one card. Now it
    reads the card from the PR itself: one small query."""
    gql = BoardGql([_node(40, board.AUTO_REVIEW), _node(41, board.AUTO_REVIEW)])
    adv, moved = real_board(monkeypatch, gql)
    assert boardflow.minbot_repo(adv, 41, TS)
    assert gql.pages == 0 and gql.prs == [(TS, 41)] and gql.items == []
    assert moved == [('I41', board.AUTO_REVIEW, board.READY)]


def test_a_card_that_changed_after_the_board_read_is_checked_as_it_is_now(monkeypatch):
    """Class 1: the board read is stale by the time a later PR's check runs. A card that left
    Auto Review, closed or got the human-review label since then is acted on as it is now."""
    nodes = [_node(n, board.AUTO_REVIEW) for n in (40, 41, 42, 43)]
    later = {'I40': _node(40, board.HUMAN_REVIEW), 'I41': _node(41, board.AUTO_REVIEW, state='CLOSED'),
             'I42': None, 'I43': _node(43, board.AUTO_REVIEW, labels=['human-review'])}
    gql = BoardGql(nodes, later)
    adv, moved = real_board(monkeypatch, gql)
    assert boardflow.board_pass(adv, B6) == [43]
    assert moved == [('I43', board.AUTO_REVIEW, board.HUMAN_REVIEW)]
    assert sum('is not in Auto Review' in x for x in adv.lines) == 3 and gql.pages == 2


def test_a_card_read_keeps_the_repo_apart_from_a_same_number_pr(monkeypatch):
    """Class 4: the re-read card must be the same repo's PR, not a same-number PR elsewhere."""
    gql = BoardGql([_node(40, board.AUTO_REVIEW), _node(41, board.AUTO_REVIEW)],
                   {'I40': _node(40, board.AUTO_REVIEW, repo='tangentcode/methodology')})
    adv, moved = real_board(monkeypatch, gql)
    assert boardflow.board_pass(adv, B6) == [41] and [m[0] for m in moved] == ['I41']


def test_every_gate_condition_keeps_the_pr_in_auto_review(monkeypatch):
    """The MinBot gate of a board without staging (Codex on PR #47 found each one)."""
    ok = dict(codex_pr('h' * 40, clean=True), isDraft=False, mergeable='MERGEABLE', body='', baseRefName='main')
    cases = [(dict(ok, mergeable='CONFLICTING'), 'conflicts'),
             (dict(ok, baseRefName='deploy'), 'targets deploy, not main'),
             (dict(codex_pr('h' * 40, findings=True), isDraft=False, mergeable='MERGEABLE', body='',
                   baseRefName='main'), 'open Codex thread'),
             (dict(ok, body='## Question for Michal\nOld or new colors?'), 'open question for Michal')]
    for d, why in cases:
        adv, moved = gate_cols(monkeypatch, {board.AUTO_REVIEW: [pr(47, labels=['human-review'])]}, {47: d})
        assert not boardflow.minbot_repo(adv, 47, TS) and moved == [], why
        assert why in adv.lines[-1] and 'stays in Auto Review' in adv.lines[-1]
    adv, moved = gate_cols(monkeypatch, {board.AUTO_REVIEW: [pr(47)]}, runs='failure')
    assert not boardflow.minbot_repo(adv, 47, TS) and 'CI is not green' in adv.lines[-1]

