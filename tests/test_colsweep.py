"""The column sweep (tangentswarm #265): cards that sit in a column they do not belong in go to
a valid column. Every board read, move and issue close is a fake: no network in these tests."""
import threading

import pytest

from tangentswarm import board, cardmove, colsweep

TS = 'tangentcode/tangentswarm'
METH = 'tangentcode/methodology'
B = board.Board(6, 'P6', 'SF', {c: f'opt-{c}' for c in board.COLUMNS}, [TS, METH], False)


def issue(n, col, state='OPEN', reason=None, prs=(), repo=TS, partial=False):
    return {'id': f'I-{repo}-{n}', 'fieldValueByName': {'name': col, 'optionId': B.option[col]} if col else None,
            'content': {'__typename': 'Issue', 'number': n, 'state': state, 'stateReason': reason,
                        'url': f'https://github.com/{repo}/issues/{n}', 'repository': {'nameWithOwner': repo},
                        'closedByPullRequestsReferences': {'pageInfo': {'hasNextPage': partial}, 'nodes': [
                            {'number': p[0], 'state': p[1], 'merged': p[1] == 'MERGED',
                             'baseRefName': p[2] if len(p) > 2 else 'main', 'repository': {'nameWithOwner': repo}}
                            for p in prs]}}}


def pr(n, col, state='OPEN', draft=False, repo=TS, base='main'):
    return {'id': f'P-{repo}-{n}', 'fieldValueByName': {'name': col, 'optionId': B.option[col]} if col else None,
            'content': {'__typename': 'PullRequest', 'number': n, 'state': state, 'merged': state == 'MERGED',
                        'isDraft': draft, 'baseRefName': base, 'url': f'https://github.com/{repo}/pull/{n}',
                        'repository': {'nameWithOwner': repo}}}


class Fake:
    """A board in memory: gql answers the items query and the one-card query; move and close
    change the board, as GitHub would."""

    def __init__(self, nodes, b=B):
        self.b = b
        self.nodes = {x['id']: x for x in nodes}
        self.moves, self.closed, self.records, self.reads = [], [], [], 0
        self.before_reread = None  # a hook: change the board between the read and the action

    def gql(self, q, **v):
        if 'node(id:' in q:
            if self.before_reread:
                self.before_reread(self)
            return {'node': self.nodes.get(v['id'])}
        self.reads += 1
        return {'organization': {'projectV2': {'items': {
            'nodes': list(self.nodes.values()), 'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}}

    def set_col(self, item, col):
        self.nodes[item]['fieldValueByName'] = {'name': col, 'optionId': self.b.option.get(col)}

    def move(self, c, to, b):
        self.moves.append((c['repo'], c['n'], c['col'], to))
        self.set_col(c['item'], to)

    def close(self, c, why):
        self.closed.append((c['repo'], c['n']))
        node = self.nodes[c['item']]['content']
        node.update(state='CLOSED', stateReason='COMPLETED')

    def run(self, apply=True, held=None, tmp=None, **kw):
        kw.setdefault('move', self.move)
        kw.setdefault('close', self.close)
        return colsweep.run(self.gql, apply=apply, boards=[self.b], held=held or (lambda c: False),
                            record=lambda text, c: self.records.append(text), lock=tmp, **kw)


@pytest.fixture
def lock(tmp_path):
    return tmp_path / 'colsweep.lock'


# -- one test per placement of the issue ----------------------------------------------------

def test_an_open_issue_in_parked_goes_to_triage_and_a_later_sweep_leaves_it(lock):
    """platform #161 and #163: issue cards still sat in Parked."""
    f = Fake([issue(161, board.BLOCKED), issue(163, board.BLOCKED)])
    f.run(tmp=lock)
    assert f.moves == [(TS, 161, board.BLOCKED, board.TRIAGE), (TS, 163, board.BLOCKED, board.TRIAGE)]
    assert len(f.records) == 2
    f.moves.clear()
    assert f.run(tmp=lock) == ['every card is in a valid column'] and f.moves == []


@pytest.mark.parametrize('col', colsweep.PR_FLOW_COLS)
def test_an_open_issue_in_another_pr_column_goes_to_backlog(col, lock):
    f = Fake([issue(5, col)])
    f.run(tmp=lock)
    assert f.moves == [(TS, 5, col, board.BACKLOG)]
    f.moves.clear()
    f.run(tmp=lock)
    assert f.moves == []


def test_an_open_issue_in_a_pr_column_with_an_open_pr_goes_to_active(lock):
    f = Fake([issue(5, board.AUTO_REVIEW, prs=[(9, 'OPEN')])])
    f.run(tmp=lock)
    assert f.moves == [(TS, 5, board.AUTO_REVIEW, board.ACTIVE)]
    f.moves.clear()
    f.run(tmp=lock)
    assert f.moves == []


def test_an_open_issue_in_canceled_stays_in_canceled(lock):
    """tangentswarm #753 (platform #450): Michal canceled an issue and left it open on purpose."""
    f = Fake([issue(450, board.CANCELED), issue(451, board.CANCELED, prs=[(9, 'OPEN')]),
              issue(452, board.CANCELED, prs=[(10, 'MERGED')])])
    lines = f.run(tmp=lock)
    assert f.moves == [] and f.closed == [] and lines == ['every card is in a valid column']
    f.run(tmp=lock)  # a second pass leaves it too
    assert f.moves == [] and f.closed == []


def test_an_open_issue_in_blocked_without_the_label_still_goes_to_triage(lock):
    """tangentswarm #753 keeps the Blocked rule."""
    f = Fake([issue(7, board.BLOCKED)])
    f.run(tmp=lock)
    assert f.moves == [(TS, 7, board.BLOCKED, board.TRIAGE)]


def test_an_open_issue_in_done_with_a_merged_pr_is_closed_and_stays_in_done(lock):
    """platform #353: an open issue in Done. The work is done (a merged PR closes it): close it."""
    f = Fake([issue(353, board.DONE, prs=[(400, 'MERGED')])])
    lines = f.run(tmp=lock)
    assert f.closed == [(TS, 353)] and f.moves == [] and 'PR #400, merged into main' in lines[0]
    f.closed.clear()
    assert f.run(tmp=lock) == ['every card is in a valid column'] and f.closed == []


def test_an_open_issue_in_done_with_no_merged_pr_goes_back_to_a_working_column(lock):
    f = Fake([issue(353, board.DONE), issue(354, board.DONE, prs=[(401, 'OPEN'), (402, 'CLOSED')])])
    f.run(tmp=lock)
    assert f.closed == []
    assert f.moves == [(TS, 353, board.DONE, board.BACKLOG), (TS, 354, board.DONE, board.ACTIVE)]
    f.moves.clear()
    f.run(tmp=lock)
    assert f.moves == []


def test_a_closed_issue_in_done_is_fine(lock):
    f = Fake([issue(1, board.DONE, state='CLOSED', reason='COMPLETED'),
              issue(2, board.DONE, state='CLOSED', reason='NOT_PLANNED')])
    assert f.run(tmp=lock) == ['every card is in a valid column'] and f.moves == []


@pytest.mark.parametrize('col', [board.TRIAGE, board.DISCUSS, board.BACKLOG, board.BLOCKED, board.IN_PROGRESS])
def test_a_closed_issue_elsewhere_follows_122(col, lock):
    """tangentswarm #122: Done when completed, Canceled when not planned or a duplicate."""
    f = Fake([issue(1, col, state='CLOSED', reason='COMPLETED'),
              issue(2, col, state='CLOSED', reason='NOT_PLANNED'),
              issue(3, col, state='CLOSED', reason='DUPLICATE')])
    f.run(tmp=lock)
    assert f.moves == [(TS, 1, col, board.DONE), (TS, 2, col, board.CANCELED), (TS, 3, col, board.CANCELED)]
    f.moves.clear()
    f.run(tmp=lock)
    assert f.moves == []


def test_a_closed_issue_in_canceled_moves_only_when_completed(lock):
    f = Fake([issue(1, board.CANCELED, state='CLOSED', reason='COMPLETED'),
              issue(2, board.CANCELED, state='CLOSED', reason='NOT_PLANNED')])
    f.run(tmp=lock)
    assert f.moves == [(TS, 1, board.CANCELED, board.DONE)]


# -- a pull request in an issue column ------------------------------------------------------

@pytest.mark.parametrize('col', colsweep.ISSUE_COLS)
def test_a_pr_in_an_issue_column_goes_to_its_pr_column(col, lock):
    """platform PR #704 sat in Discuss."""
    f = Fake([pr(704, col, draft=True), pr(705, col), pr(706, col, state='MERGED'), pr(707, col, state='CLOSED')])
    f.run(tmp=lock)
    assert f.moves == [(TS, 704, col, board.IN_PROGRESS), (TS, 705, col, board.AUTO_REVIEW),
                       (TS, 706, col, board.DONE), (TS, 707, col, board.CANCELED)]
    f.moves.clear()
    assert f.run(tmp=lock) == ['every card is in a valid column'] and f.moves == []


def test_valid_cards_are_left_alone(lock):
    f = Fake([issue(1, board.TRIAGE), issue(2, board.ACTIVE, prs=[(3, 'OPEN')]), issue(4, board.NEEDS_INPUT),
              issue(8, None, state='CLOSED', reason='COMPLETED'), pr(9, None), pr(3, board.IN_PROGRESS, draft=True), pr(5, board.NEEDS_INPUT), pr(6, board.DONE,
                                                                                                state='MERGED'),
              pr(7, board.BLOCKED, draft=True)])
    assert f.run(tmp=lock) == ['every card is in a valid column'] and f.moves == []


def test_an_open_issue_with_an_empty_status_goes_to_triage(lock):
    """tangentswarm #1018: platform #1505 to #1515 sat on the board with no Status."""
    f = Fake([issue(1505, None), issue(1515, None, prs=[(9, 'OPEN')])])
    lines = f.run(tmp=lock)
    assert f.moves == [(TS, 1505, None, board.TRIAGE), (TS, 1515, None, board.TRIAGE)]
    assert len(f.records) == 2 and f'moved {TS}#1505 (no Status) -> Triage' in lines[0]


def test_an_empty_status_set_between_the_read_and_the_move_is_kept(lock):
    f = Fake([issue(8, None)])
    f.before_reread = lambda fk: fk.set_col(f'I-{TS}-8', board.BACKLOG)
    lines = f.run(tmp=lock)
    assert f.moves == [] and f.records == [] and 'changed since the read' in lines[0]


@pytest.mark.parametrize('age, moves', [(-1, 0), (1, 1)], ids=['inside the grace', 'after the grace'])
def test_a_new_card_with_an_empty_status_waits_for_its_filer(age, moves, lock, monkeypatch):
    """tangentswarm #502: the filer adds the card and sets its Status in two calls."""
    from datetime import datetime, timezone
    from tangentswarm import webhook
    monkeypatch.setattr(webhook, 'NEW_ISSUE_GRACE', 600)
    now = 1_800_000_000
    monkeypatch.setattr(colsweep.time, 'time', lambda: now)
    at = datetime.fromtimestamp(now - webhook.NEW_ISSUE_GRACE - age, timezone.utc)
    f = Fake([dict(issue(8, None), createdAt=at.strftime('%Y-%m-%dT%H:%M:%SZ'))])
    lines = f.run(tmp=lock)
    assert len(f.moves) == moves and ('the card is new' in lines[0]) == (not moves)


def test_a_launch_in_flight_or_a_board_with_no_triage_leaves_an_empty_status(lock):
    f = Fake([issue(8, None)])
    assert 'a launch is in flight' in f.run(held=lambda c: True, tmp=lock)[0] and f.moves == []
    b = board.Board(6, 'P6', 'SF', {k: v for k, v in B.option.items() if k != board.TRIAGE}, [TS], False)
    f = Fake([issue(8, None)], b=b)
    assert 'has no Triage column' in f.run(tmp=lock)[0] and f.moves == []


def test_a_rate_limited_move_never_overwrites_a_status_set_during_the_first_try(monkeypatch):
    """tangentswarm #1018: the filer's Status lands while the first try fails on a rate limit."""
    status, tries = [None], []

    def limited(*a, **kw):
        tries.append(1)
        status[0] = board.BACKLOG
        raise RuntimeError('API rate limit exceeded for user ID 1')
    monkeypatch.setattr(board, '_move', limited)
    monkeypatch.setattr(board, 'item_column', lambda *a, **kw: status[0])
    monkeypatch.setattr(board, 'MOVE_SLEEP', [lambda s: None])
    c = colsweep.card_of(issue(8, None), B)
    with pytest.raises(cardmove.Changed):
        colsweep.default_move({})(c, board.TRIAGE, B)
    assert len(tries) == 1


# -- the self-check classes (AGENTS.md) -----------------------------------------------------

def test_a_card_moved_between_the_read_and_the_move_is_skipped(lock):
    """Class 1: Michal moves the card after the board read; the sweep must not undo his move."""
    f = Fake([issue(161, board.BLOCKED)])
    f.before_reread = lambda fk: fk.set_col(f'I-{TS}-161', board.BACKLOG)
    lines = f.run(tmp=lock)
    assert f.moves == [] and f.records == [] and 'changed since the read' in lines[0]


def test_an_issue_closed_between_the_read_and_the_close_is_not_closed_twice(lock):
    """Class 1 and 5: another pass (or a person) closed it first."""
    f = Fake([issue(353, board.DONE, prs=[(400, 'MERGED')])])
    f.before_reread = lambda fk: fk.nodes[f'I-{TS}-353']['content'].update(state='CLOSED', stateReason='COMPLETED')
    f.run(tmp=lock)
    assert f.closed == [] and f.records == []


def test_a_failed_move_records_nothing_and_the_next_pass_tries_again(lock):
    """Class 3: the outcome, not the attempt."""
    f = Fake([issue(161, board.BLOCKED)])

    def boom(c, to, b):
        raise RuntimeError('gh failed')
    lines = f.run(tmp=lock, move=boom)
    assert f.records == [] and 'failed' in lines[0]
    f.run(tmp=lock)
    assert f.moves == [(TS, 161, board.BLOCKED, board.TRIAGE)] and len(f.records) == 1


def test_a_failed_close_records_nothing(lock):
    f = Fake([issue(353, board.DONE, prs=[(400, 'MERGED')])])

    def boom(c, why):
        raise RuntimeError('gh failed')
    f.run(tmp=lock, close=boom)
    assert f.records == []


def test_the_same_number_in_two_repos_does_not_collide(lock):
    """Class 4: tangentswarm #5 is an open issue in Parked; methodology #5 is a valid PR."""
    f = Fake([issue(5, board.BLOCKED, repo=TS), pr(5, board.IN_PROGRESS, draft=True, repo=METH),
              issue(9, board.DONE, prs=[(5, 'MERGED')], repo=METH)])
    lines = f.run(tmp=lock)
    assert f.moves == [(TS, 5, board.BLOCKED, board.TRIAGE)] and f.closed == [(METH, 9)]
    assert any(ln.startswith(f'moved {TS}#5 ') for ln in lines)


def test_a_pr_of_another_repo_does_not_count_as_the_issues_pr(lock):
    """Class 4: a merged PR of another repo with the same number does not close the issue."""
    node = issue(353, board.DONE)
    node['content']['closedByPullRequestsReferences']['nodes'].append(
        {'number': 400, 'state': 'MERGED', 'merged': True, 'repository': {'nameWithOwner': 'other/repo'}})
    f = Fake([node])
    f.run(tmp=lock)
    assert f.closed == [] and f.moves == [(TS, 353, board.DONE, board.BACKLOG)]


def test_two_passes_at_the_same_time_act_once(lock):
    """Class 2 and 5: the watchdog thread and swarm-colsweep --apply run together."""
    f = Fake([issue(353, board.DONE, prs=[(400, 'MERGED')]), issue(161, board.BLOCKED)])
    gate = threading.Barrier(2)
    ts = [threading.Thread(target=lambda: (gate.wait(), f.run(tmp=lock))) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert f.closed == [(TS, 353)] and f.moves == [(TS, 161, board.BLOCKED, board.TRIAGE)]


# -- holds and limits ------------------------------------------------------------------------

def test_an_issue_with_a_launch_in_flight_is_left_alone(lock):
    f = Fake([issue(5, board.IN_PROGRESS)])
    lines = f.run(tmp=lock, held=lambda c: c['n'] == 5)
    assert f.moves == [] and 'launch is in flight' in lines[0]


def test_a_board_with_no_target_column_leaves_the_card(lock):
    b = board.Board(7, 'P7', 'SF', {c: (None if c == board.CANCELED else f'opt-{c}') for c in board.COLUMNS},
                    [TS], False)
    f = Fake([issue(2, board.TRIAGE, state='CLOSED', reason='NOT_PLANNED')], b=b)
    lines = f.run(tmp=lock)
    assert f.moves == [] and 'no Canceled column' in lines[0]


def test_a_manager_board_is_not_swept(lock):
    b = board.Board(8, 'P8', 'SF', B.option, [TS], False, flow='manager')
    f = Fake([issue(161, board.BLOCKED)], b=b)
    f.run(tmp=lock)
    assert f.moves == [] and f.reads == 0


def test_a_dry_run_moves_nothing(lock):
    f = Fake([issue(161, board.BLOCKED), issue(353, board.DONE, prs=[(400, 'MERGED')])])
    lines = f.run(apply=False, tmp=lock)
    assert f.moves == [] and f.closed == [] and f.records == []
    assert lines[0].startswith(f'would move {TS}#161 Blocked -> Triage')
    assert lines[1].startswith(f'would close {TS}#353')


def test_a_failed_board_read_is_one_line(lock):
    def gql(q, **v):
        raise RuntimeError('rate limit')
    lines = colsweep.run(gql, apply=True, boards=[B], held=lambda c: False, move=None, close=None,
                         record=lambda *a: None, lock=lock)
    assert lines == ['Project 6 not read: RuntimeError: rate limit']


def test_the_default_close_closes_as_completed_in_the_cards_repo():
    calls = []
    colsweep.default_close(sh=calls.append)({'n': 353, 'repo': TS}, 'merged PR #400 closes it')
    assert calls[0][:7] == ['gh', 'issue', 'close', '353', '-R', TS, '--reason'] and calls[0][7] == 'completed'
    from tangentswarm import webhook
    assert calls[0][-1].endswith(webhook.NOTE_MARK)  # tangentswarm #1024: posted as tangentstorm


def test_the_default_move_names_the_board_repo_and_kind(monkeypatch):
    calls = []
    monkeypatch.setattr(board, 'move_card', lambda g, item, col, sh=None, **kw: calls.append((item, col, kw)))
    colsweep.default_move({'gql': None})({'item': 'X', 'n': 5, 'repo': TS, 'kind': 'issue', 'col': board.BLOCKED},
                                         board.TRIAGE, B)
    assert calls == [('X', board.TRIAGE, dict(n=5, b=B, repo=TS, kind='issue', frm=board.BLOCKED))]


def test_the_watchdog_runs_the_column_sweep_with_the_sweep():
    from tangentswarm import watchdog as WD
    calls = []
    w = WD.Watchdog(g={'gql': None}, colsweep=lambda now: calls.append(now) or ['x'], out=lambda line: None,
                    panes=type('P', (), {'latest': {}})())
    assert w.colsweep_pass(5.0) == ['x'] and calls == [5.0]


# -- Codex on PR #309 ----------------------------------------------------------------------

@pytest.mark.parametrize('col', [board.DISCUSS, board.BACKLOG])
def test_a_pr_merged_into_another_branch_goes_to_in_progress_not_done(col, lock):
    """P1: a PR merged into a feature branch has not reached main (as watchdog.done_target)."""
    f = Fake([pr(704, col, state='MERGED', base='feature'), pr(705, col, state='MERGED')])
    f.run(tmp=lock)
    assert f.moves == [(TS, 704, col, board.IN_PROGRESS), (TS, 705, col, board.DONE)]


def test_the_base_branch_comes_from_the_board_config(lock):
    b = board.Board(9, 'P9', 'SF', B.option, [TS], False, base='develop')
    f = Fake([pr(1, board.DISCUSS, state='MERGED', base='develop'), pr(2, board.DISCUSS, state='MERGED'),
              issue(3, board.DONE, prs=[(4, 'MERGED', 'develop')]), issue(5, board.DONE, prs=[(6, 'MERGED')])], b=b)
    lines = f.run(tmp=lock)
    assert f.moves == [(TS, 1, board.DISCUSS, board.DONE), (TS, 2, board.DISCUSS, board.IN_PROGRESS)]
    assert f.closed == [(TS, 3)] and any('#5' in ln and 'person looks' in ln for ln in lines)


def test_an_open_issue_in_done_whose_pr_merged_into_another_branch_is_not_closed(lock):
    """The same class: a merge into a feature branch is not done work."""
    f = Fake([issue(353, board.DONE, prs=[(400, 'MERGED', 'feature')])])
    lines = f.run(tmp=lock)
    assert f.closed == [] and f.moves == [] and f.records == []
    assert 'merged into feature, not main' in lines[0]


@pytest.mark.parametrize('col', [board.IN_PROGRESS, board.DONE])
def test_a_cut_short_closing_pr_list_leaves_the_card(col, lock):
    """P1: an issue with more closing PRs than one read shows may have an open PR the read
    missed: no Backlog move, no close decision on a part of the list."""
    f = Fake([issue(5, col, prs=[(n, 'CLOSED') for n in range(50)], partial=True)])
    lines = f.run(tmp=lock)
    assert f.moves == [] and f.closed == [] and 'a person looks' in lines[0]


def test_a_cut_short_list_with_a_merged_pr_into_main_still_closes(lock):
    """A merged PR into main in the part read is proof enough: the work is done."""
    f = Fake([issue(5, board.DONE, prs=[(9, 'MERGED')], partial=True)])
    f.run(tmp=lock)
    assert f.closed == [(TS, 5)]


def test_a_cut_short_list_does_not_hold_an_issue_in_parked(lock):
    f = Fake([issue(5, board.BLOCKED, partial=True)])
    f.run(tmp=lock)
    assert f.moves == [(TS, 5, board.BLOCKED, board.TRIAGE)]
