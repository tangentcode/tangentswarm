"""tangentswarm #95: every server move into In Progress converts the PR to a draft."""
import subprocess

import pytest

from tangentswarm import board, flow as F, mainmerge as M, watchdog as WD

PLATFORM = 'tangentcode/platform'
B2 = board.Board(9, 'P9', 'F9', {c: f'o-{c}' for c in board.COLUMNS}, ['o/a', 'o/b'], False)


def _gate():
    return {'OPT': {}, 'project_id': lambda: 'P', 'STATUS_FIELD': 'S'}


# -- board.move_card ----------------------------------------------------------------------

def test_a_pr_move_into_in_progress_makes_it_a_draft():
    calls = []
    board.move_card(_gate(), 'I7', board.IN_PROGRESS, calls.append, n=7)
    assert calls[0][:3] == ['gh', 'project', 'item-edit']
    assert board.DRAFTED == [(7, PLATFORM)]  # the default board's only repo


def test_other_columns_issues_and_moves_with_no_number_stay_as_they_are():
    calls = []
    for col in (board.AUTO_REVIEW, board.READY, board.STAGING, board.HUMAN_REVIEW, board.BACKLOG):
        board.move_card(_gate(), 'I7', col, calls.append, n=7)
    for col in board.DRAFT_COLS:
        board.move_card(_gate(), 'I7', col, calls.append, n=None)      # no PR number
        board.move_card(_gate(), 'I7', col, calls.append, n=7, kind='issue')
    assert board.DRAFTED == [] and len(calls) == 11


def test_a_pr_move_into_needs_input_or_parked_makes_it_a_draft():
    """tangentswarm #266: platform #759 was moved into Needs Input and stayed ready for review."""
    calls = []
    board.move_card(_gate(), 'I7', board.NEEDS_INPUT, calls.append, n=7)
    board.move_card({}, 'I8', board.BLOCKED, calls.append, n=8, b=B2, repo='o/a')
    assert board.DRAFTED == [(7, PLATFORM), (8, 'o/a')]


def test_the_repo_comes_from_the_caller_on_a_board_with_more_than_one_repo():
    calls = []
    board.move_card({}, 'I3', board.IN_PROGRESS, calls.append, n=3, b=B2, repo='o/b')
    assert board.DRAFTED == [(3, 'o/b')]
    board.move_card({}, 'I3', board.IN_PROGRESS, calls.append, n=3, b=B2)
    assert board.DRAFTED[-1] == (3, None)  # make_draft logs the missing repo; the move stands


def test_a_failed_move_does_not_draft():
    def boom(argv):
        raise RuntimeError('gh down')
    try:
        board.move_card(_gate(), 'I7', board.IN_PROGRESS, boom, n=7)
    except RuntimeError:
        pass
    assert board.DRAFTED == []


# -- board.make_draft (the real one, with a fake gh) --------------------------------------

def test_make_draft_runs_gh_pr_ready_undo():
    calls = []
    assert board.REAL_MAKE_DRAFT(447, PLATFORM, calls.append) is True
    assert calls == [['gh', 'pr', 'ready', '447', '-R', PLATFORM, '--undo']]


def test_make_draft_never_raises():
    def boom(argv):
        raise RuntimeError('gh down')
    assert board.REAL_MAKE_DRAFT(447, PLATFORM, boom) is False
    bad = lambda argv: subprocess.CompletedProcess(argv, 1, '', 'HTTP 502')
    assert board.REAL_MAKE_DRAFT(447, PLATFORM, bad) is False
    calls = []
    assert board.REAL_MAKE_DRAFT(447, None, calls.append) is False and calls == []


def test_make_draft_without_sh_uses_tick_sh(monkeypatch):
    from tangentswarm import tick
    ran = []
    monkeypatch.setattr(tick, 'sh', lambda argv, check=False: ran.append((argv, check)))
    assert board.REAL_MAKE_DRAFT(5, PLATFORM) is True
    assert ran == [(['gh', 'pr', 'ready', '5', '-R', PLATFORM, '--undo'], True)]


# -- tangentswarm #134: a draft is never merge-ready ---------------------------------------

def test_make_draft_also_removes_merge_ready_and_pre_merging():
    """platform #528: rejected into In Progress, made a draft, and kept merge-ready."""
    calls = []
    assert board.REAL_MAKE_DRAFT(528, PLATFORM, calls.append) is True
    assert calls == [['gh', 'pr', 'ready', '528', '-R', PLATFORM, '--undo']]
    assert F.LABELS_WRITTEN == [(528, 'remove', [F.MERGE_READY]), (528, 'remove', [F.PRE_MERGING])]


def test_the_labels_go_to_the_prs_own_repo(monkeypatch):
    seen = []
    monkeypatch.setattr(F, 'label_write', lambda n, op, names, repo=F.REPO: seen.append((n, op, names, repo)))
    assert board.REAL_MAKE_DRAFT(9, 'o/b', lambda argv: None) is True
    assert seen == [(9, 'remove', [F.MERGE_READY], 'o/b'), (9, 'remove', [F.PRE_MERGING], 'o/b')]


def test_the_labels_go_also_when_the_draft_conversion_fails():
    def boom(argv):
        raise RuntimeError('gh down')
    assert board.REAL_MAKE_DRAFT(528, PLATFORM, boom) is False
    assert [w[2] for w in F.LABELS_WRITTEN] == [[F.MERGE_READY], [F.PRE_MERGING]]


def test_a_label_the_pr_does_not_carry_is_not_an_error(monkeypatch):
    monkeypatch.setattr(F, 'label_write', lambda n, op, names, repo=F.REPO: "HTTP 404: Label does not exist")
    assert board.REAL_MAKE_DRAFT(528, PLATFORM, lambda argv: None) is True
    monkeypatch.setattr(F, 'label_write', lambda n, op, names, repo=F.REPO: "'merge-ready' not found")
    assert board.REAL_MAKE_DRAFT(528, PLATFORM, lambda argv: None) is True


def test_a_failed_label_removal_is_logged_and_never_raises(monkeypatch):
    from tangentswarm import eventdb
    logged = []
    monkeypatch.setattr(eventdb, 'log_event', lambda kind, **kw: logged.append((kind, kw)))
    monkeypatch.setattr(F, 'label_write', lambda n, op, names, repo=F.REPO: 'HTTP 502')
    assert board.REAL_MAKE_DRAFT(528, PLATFORM, lambda argv: None) is False
    drop = [kw for kind, kw in logged if kw.get('action') == 'drop-labels']
    assert len(drop) == 1 and 'merge-ready: HTTP 502' in drop[0]['error'] and 'pre-merging' in drop[0]['error']

    def raises(n, op, names, repo=F.REPO):
        raise OSError('no minbot')
    monkeypatch.setattr(F, 'label_write', raises)
    assert board.REAL_MAKE_DRAFT(528, PLATFORM, lambda argv: None) is False


def test_no_repo_means_no_label_write():
    assert board.REAL_MAKE_DRAFT(528, None, lambda argv: None) is False
    assert F.LABELS_WRITTEN == []


def test_the_webhook_reject_drafts_through_make_draft(monkeypatch):
    """The #528 path: webhook draft() goes through board.make_draft, so it drops the labels."""
    from tangentswarm import webhook as W
    monkeypatch.setattr(board, 'make_draft', board.REAL_MAKE_DRAFT)
    calls = []
    x = W.Executor(g=_gate(), sh=calls.append)
    x.draft(528)
    assert x.done == ['#528 is a draft']
    assert calls == [['gh', 'pr', 'ready', '528', '-R', x.repo, '--undo']]
    assert F.LABELS_WRITTEN == [(528, 'remove', [F.MERGE_READY]), (528, 'remove', [F.PRE_MERGING])]


# -- the movers ---------------------------------------------------------------------------

def _no_gh_move(monkeypatch):
    moved = []
    monkeypatch.setattr(board, '_move', lambda g, item, col, sh=None, b=None: moved.append((item, col)))
    return moved


def test_the_pull_sends_a_conflicting_staging_pr_back_as_a_draft(monkeypatch):
    """The #95 case: platform #447 went Staging -> In Progress and stayed ready for review."""
    moved = _no_gh_move(monkeypatch)
    f = F.Flow(dry_run=False, out=lambda l: None, g=_gate())
    f.give_worker = lambda n, text, priority=False, queue=False: (0, 'sent')
    p = dict(number=447, head='h' * 40, item='I447', col=board.STAGING)
    assert f.fail(p, 'conflicts with main') is True
    assert moved == [('I447', board.IN_PROGRESS)] and board.DRAFTED == [(447, PLATFORM)]


def test_the_pull_with_no_worker_still_moves_and_drafts(monkeypatch):
    """tangentswarm #101 (drop parking): with no worker the card goes to In Progress anyway,
    as a draft, and waits there for a Claude."""
    moved = _no_gh_move(monkeypatch)
    f = F.Flow(dry_run=False, out=lambda l: None, g=_gate())
    f.give_worker = lambda n, text, priority=False, queue=False: (3, 'no slot')
    assert f.fail(dict(number=447, head='h' * 40, item='I447', col=board.STAGING), 'conflicts') is True
    assert moved == [('I447', board.IN_PROGRESS)] and board.DRAFTED == [(447, PLATFORM)]


def test_the_main_merge_recheck_gives_the_mover_the_pr_number(tmp_path, monkeypatch):
    monkeypatch.setattr(M, 'RELAY_DIR', tmp_path, raising=False)
    moved = _no_gh_move(monkeypatch)
    staging = [dict(number=12, head='a' * 40, item='I12')]
    out = M.recheck(staging, 'm' * 40, lambda m, h: False,
                    lambda item, col, n=None: board.move_card(_gate(), item, col, n=n), lambda s: None,
                    cache_path=tmp_path / 'c', give=lambda p, text, path: (True, 'sent'))
    assert out == [12] and moved == [('I12', board.IN_PROGRESS)] and board.DRAFTED == [(12, PLATFORM)]


def test_the_watchdog_sweep_drafts_an_open_pr_it_takes_out_of_done(monkeypatch):
    moved = _no_gh_move(monkeypatch)
    w = WD.Watchdog(g=_gate(), panes=type('P', (), {'latest': {}})(), out=lambda line: None,
                    alert=lambda *a, **k: True, incident=lambda *a, **k: None)
    monkeypatch.setattr('tangentswarm.alerts.record', lambda *a, **k: None)
    w.sweep_move(31, 'I31', board.DONE, board.IN_PROGRESS, 'an open PR in Done')
    w.sweep_move(32, 'I32', board.IN_PROGRESS, board.BACKLOG, 'an issue card with no PR')
    assert moved == [('I31', board.IN_PROGRESS), ('I32', board.BACKLOG)]
    assert board.DRAFTED == [(31, PLATFORM)]


# -- tangentswarm #266: a move into a draft column by anyone (the webhook 'draft' action) --------

def _move(frm, to, who='tangentcode-minbot[bot]', b=board.DEFAULT):
    return {'action': 'edited', 'sender': {'login': who},
            'projects_v2_item': {'content_node_id': 'PR_n', 'project_node_id': b.id},
            'changes': {'field_value': {'field_node_id': b.status_field, 'from': {'id': b.option[frm]},
                                        'to': {'id': b.option[to]}}}}


def _draft_ex(repo=PLATFORM, n=759, col=board.NEEDS_INPUT, draft=False, state='OPEN', b=board.DEFAULT):
    """An Executor whose gql answers the node read and the fresh PR card read (board.pr_card)."""
    from tangentswarm import webhook as W
    pr = {'state': state, 'isDraft': draft, 'headRefOid': 'a' * 40,
          'projectItems': {'nodes': [{'id': 'other', 'project': {'id': 'PVT_other'},
                                      'fieldValueByName': {'name': board.IN_PROGRESS}},
                                     {'id': 'I1', 'project': {'id': b.id},
                                      'fieldValueByName': {'name': col, 'optionId': b.option[col]}}]}}
    reads = []

    def gql(q, **v):
        if 'node(id:' in q:
            return {'node': {'__typename': 'PullRequest', 'number': n, 'repository': {'nameWithOwner': repo}}}
        assert q == board.PR_CARD_Q
        reads.append((v['owner'], v['name'], v['n']))
        return {'repository': {'pullRequest': pr}}
    ex = W.Executor(g={'gql': gql}, sh=lambda argv: None)
    ex.reads, ex.pr = reads, pr
    return ex


def _run(ex, payload):
    from tangentswarm import webhook as W
    for a in W.classify('projects_v2_item', payload, poke=False):
        if a.kind == 'draft':
            ex.run(a)


@pytest.mark.parametrize('frm, to', [(board.IN_PROGRESS, board.NEEDS_INPUT), (board.AUTO_REVIEW, board.IN_PROGRESS),
                                     (board.HUMAN_REVIEW, board.BLOCKED)])
def test_a_move_into_a_draft_column_by_anyone_makes_the_pr_a_draft(frm, to):
    """platform #759 went into Needs Input by a worker's move and stayed ready."""
    ex = _draft_ex(col=to)
    _run(ex, _move(frm, to))
    assert board.DRAFTED == [(759, PLATFORM)] and ex.reads == [('tangentcode', 'platform', 759)]


def test_a_late_move_event_after_the_card_moved_on_does_not_draft():
    """Class 1 and 5: the In Progress move arrives after the worker handed off to Auto Review."""
    ex = _draft_ex(col=board.AUTO_REVIEW)
    _run(ex, _move(board.NEEDS_INPUT, board.IN_PROGRESS))
    assert board.DRAFTED == [] and 'is in Auto Review now' in ex.done[-1]


def test_a_repeated_move_event_drafts_once():
    """Class 5: the same delivery twice. The second sees a draft and does nothing."""
    ex = _draft_ex()
    _run(ex, _move(board.IN_PROGRESS, board.NEEDS_INPUT))
    ex.pr['isDraft'] = True
    _run(ex, _move(board.IN_PROGRESS, board.NEEDS_INPUT))
    assert board.DRAFTED == [(759, PLATFORM)] and 'a draft already' in ex.done[-1]


def test_a_closed_pr_or_an_issue_card_is_not_drafted():
    ex = _draft_ex(state='CLOSED')
    _run(ex, _move(board.IN_PROGRESS, board.NEEDS_INPUT))
    assert board.DRAFTED == [] and 'not open' in ex.done[-1]
    from tangentswarm import webhook as W
    ex = _draft_ex()
    ex._g = {'gql': lambda q, **v: {'node': {'__typename': 'Issue', 'number': 9,
                                              'repository': {'nameWithOwner': PLATFORM}}}}
    _run(ex, _move(board.TRIAGE, board.NEEDS_INPUT))
    assert board.DRAFTED == [] and ex.done == ['draft: not a PR of this board']


def test_a_project_6_move_drafts_the_pr_of_its_own_repo_and_reads_its_own_board():
    """Class 4: tangentswarm #254 and platform #254 are two PRs; the read and the draft name the repo."""
    b6 = next(b for b in board.BOARDS if b.number == 6)
    repo = b6.repos[0]
    ex = _draft_ex(repo=repo, n=254, col=board.IN_PROGRESS, b=b6)
    _run(ex, _move(board.AUTO_REVIEW, board.IN_PROGRESS, b=b6))
    owner, name = repo.split('/')
    assert board.DRAFTED == [(254, repo)] and ex.reads == [(owner, name, 254)]


def test_a_reject_or_an_answer_gets_no_second_draft_action():
    from tangentswarm import webhook as W
    for frm in (board.HUMAN_REVIEW, board.NEEDS_INPUT):
        kinds = [a.kind for a in W.classify('projects_v2_item', _move(frm, board.IN_PROGRESS, who=W.MICHAL),
                                            poke=False)]
        assert 'draft' not in kinds and ('reject' in kinds or 'answered' in kinds)


def test_moves_out_of_draft_columns_or_on_another_field_get_no_draft_action():
    from tangentswarm import webhook as W
    for frm, to in ((board.IN_PROGRESS, board.AUTO_REVIEW), (board.NEEDS_INPUT, board.BACKLOG)):
        assert 'draft' not in [a.kind for a in W.classify('projects_v2_item', _move(frm, to), poke=False)]
    p = _move(board.AUTO_REVIEW, board.IN_PROGRESS)
    p['changes']['field_value']['field_node_id'] = 'PVTSSF_other'
    assert 'draft' not in [a.kind for a in W.classify('projects_v2_item', p, poke=False)]
