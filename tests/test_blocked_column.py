"""tangentswarm #432: the Blocked column (Parked renamed), the hold on a blocked card, and
the Start-only PR that is never asked "superseded?". No network: every read is a fake."""
import pytest

from tangentswarm import advance as A
from tangentswarm import board, colsweep, sanity
from tangentswarm import webhook as W

from test_carried import S2, codex_pr, make_world
from test_colsweep import B, TS, Fake as SweepFake, issue
from test_webhook import _boom, _move_payload, _node_fake

BASE = 'b' * 40
WORK = 'c' * 40


# -- the rename: Parked is Blocked, matched by option id; the old name still works -----------

def test_the_column_key_is_blocked_and_the_old_name_maps_to_it():
    assert board.BLOCKED == 'Blocked' and board.BLOCKED in board.COLUMNS and board.BLOCKED in board.DRAFT_COLS
    assert board.column({'name': 'Parked'}) == board.BLOCKED      # no known option id: the name
    assert board.column({'name': 'Blocked'}) == board.BLOCKED
    assert 'Parked' in board.event_names(board.BLOCKED)             # an old timeline event


def test_a_config_with_the_old_parked_key_gives_the_blocked_option():
    assert board._options({'Parked': 'opt-x'})[board.BLOCKED] == 'opt-x'
    assert board._options({'Blocked': 'opt-new', 'Parked': 'opt-old'})[board.BLOCKED] == 'opt-new'
    assert board._options(None)[board.BLOCKED] is None


def test_a_status_value_is_matched_by_option_id_whatever_its_name():
    oid = board.OPTION.get(board.BLOCKED)
    if oid:
        assert board.column({'name': 'Parked', 'optionId': oid}) == board.BLOCKED
        assert board.column({'name': 'Anything', 'optionId': oid}) == board.BLOCKED


# -- 2. a PR whose only commit is the empty Start commit is not superseded -------------------

def start_commits(head, *rest):
    """stackCommits of a PR: head first, then its first-parent chain (headline, oid) pairs."""
    chain = [(head[0], head[1])] + list(rest)
    nodes = []
    for i, (headline, oid) in enumerate(chain):
        parent = chain[i + 1][1] if i + 1 < len(chain) else BASE
        nodes.append({'commit': {'oid': oid, 'messageHeadline': headline, 'parents': {'nodes': [{'oid': parent}]}}})
    return {'totalCount': len(nodes), 'nodes': nodes}


def start_only_pr(n=819, head=S2, msg=None):
    return codex_pr(n=n, head=head, changed=0, stackCommits=start_commits((msg or f'Start #{n}', head)))


@pytest.mark.parametrize('msg', ['Start #819', 'Start work on tangentswarm #819'])
def test_minbot_check_calls_a_start_only_pr_unbuilt_not_empty(msg):
    kind, why = A.minbot_check(start_only_pr(msg=msg), S2)
    assert kind == 'unbuilt' and 'never built' in why and A.EMPTY_WHY not in why


def test_an_empty_pr_with_work_after_the_start_commit_is_still_empty():
    """Platform #611: work that another PR merged first leaves an empty diff, with more commits."""
    d = codex_pr(n=611, head=S2, changed=0,
                 stackCommits=start_commits(('Merge main', S2), ('the fix', WORK), ('Start #611', BASE[:39] + 'd')))
    assert A.minbot_check(d, S2)[0] == 'empty'
    assert A.minbot_check(codex_pr(n=611, head=S2, changed=0), S2)[0] == 'empty'  # no commit read: as before


def test_a_start_only_pr_with_changed_files_is_not_unbuilt():
    d = dict(start_only_pr(), changedFiles=2)
    assert A.minbot_check(d, S2) is None or A.minbot_check(d, S2)[0] != 'unbuilt'


@pytest.mark.parametrize('col', [board.AUTO_REVIEW, board.READY])
def test_a_start_only_pr_is_not_moved_to_needs_input_or_asked_superseded(monkeypatch, col):
    w = make_world(monkeypatch)
    w['cols'] = {col: [dict(number=819, head=S2, item='I819')]}
    w['details'] = {819: start_only_pr()}
    assert w['adv']().minbot_one(819) == 0
    assert w['moves'] == [] and w['posts'] == []
    assert any('never built' in line for line in w['out'])


# -- 1. Needs Input -> Backlog on a blocked card is a hold, not an answer --------------------

class Hold:
    """The hold reads of a delivery: labels of the item and its closing issues, and the open
    native blockers of each (repo, n)."""

    def __init__(self, labels=(), issue_labels=(), blockers=None, issue=327, repo=None):
        self.labels, self.issue_labels, self.blockers = set(labels), set(issue_labels), dict(blockers or {})
        self.issue, self.repo, self.reads = issue, repo, []

    def node(self):
        lab = lambda names: {'nodes': [{'name': x} for x in names]}  # noqa: E731
        return {'labels': lab(self.labels), 'closingIssuesReferences': {'nodes': [
            {'number': self.issue, 'repository': {'nameWithOwner': self.repo or W.REPO},
             'labels': lab(self.issue_labels)}]}}

    def open_blockers(self, repo, n):
        self.reads.append((repo, n))
        got = self.blockers.get((repo, n))
        if isinstance(got, Exception):
            raise got
        return list(got or [])


def hold_fake(hold, live=board.BACKLOG, kind='PullRequest', number=541, repo=None, b=None):
    ex = _node_fake(kind, number=number, repo=repo)
    if b is not None:
        ex.board_ = b
    full = ex._g['gql']
    ex._g['gql'] = lambda q, **v: ({'repository': {'issueOrPullRequest': hold.node()}}
                                   if q == W.BLOCKED_HOLD_Q else full(q, **v))
    ex.open_blockers = hold.open_blockers
    ex.live, ex.direct, ex.parks = live, [], []
    ex.card_direct = lambda n, repo=None: ex.direct.append(n) or ('ITEM', ex.live)
    ex.park_queue = lambda *a, **k: ex.parks.append(k)
    return ex


def answered(b=None):
    return W.Action('answered', 0, 'x', dict(node='PR_x', board=(b or board.DEFAULT).number, backlog=True))


def labeled(ex):
    return [c for c in ex.calls if c[:4] == ['gh', 'api', '-X', 'POST'] and c[-1] == 'labels[]=blocked']


def moved_to(ex, col):
    return [c for c in ex.calls if c[-1] == board.OPTION[col]]


def test_the_move_is_still_classified_as_an_answer_the_executor_decides_the_hold():
    acts = W.classify('projects_v2_item', _move_payload(board.NEEDS_INPUT, board.BACKLOG))
    # tangentswarm #495: the fill follows the answer
    assert [(a.kind, a.args.get('backlog')) for a in acts] == [('answered', True), ('fill', None)]


@pytest.mark.parametrize('hold, why', [
    (dict(labels={'blocked'}), f'{W.REPO}#541 has the `blocked` label'),
    (dict(issue_labels={'blocked'}), f'{W.REPO}#327 has the `blocked` label'),
    (dict(blockers={(W.REPO, 541): ['tangentcode/platform#900']}), 'blocked by tangentcode/platform#900'),
    (dict(blockers={(W.REPO, 327): ['tangentcode/platform#901']}), 'blocked by tangentcode/platform#901'),
], ids=['label on PR', 'label on issue', 'blocker of PR', 'blocker of issue'])
def test_a_blocked_pr_is_not_resumed_and_goes_to_blocked(hold, why):
    """Platform #819 to #834: the move resumed the worker with "Build it, then push"."""
    ex = hold_fake(Hold(**hold))
    for a in W.classify('projects_v2_item', _move_payload(board.NEEDS_INPUT, board.BACKLOG)):
        ex.run(a)
    assert ex.errors == [] and ex.relays == [] and ex.wakes == []
    assert not moved_to(ex, board.IN_PROGRESS) and len(moved_to(ex, board.BLOCKED)) == 1
    # tangentswarm #590, rule 1: the issue with the open "Blocked by" link gets the label first
    want = [327, 541] if hold.get('blockers', {}).get((W.REPO, 327)) else [541]
    assert [c[4] for c in labeled(ex)] == [f'repos/{W.REPO}/issues/{x}/labels' for x in want]
    assert any('is a hold, not an answer' in d and why in d for d in ex.done)
    assert not any('Michal answered' in d for d in ex.done)


def test_a_card_with_no_blocker_is_still_an_answer():
    hold = Hold()
    ex = hold_fake(hold)
    ex.run(answered())
    assert len(ex.relays) == 1 and moved_to(ex, board.IN_PROGRESS) and not moved_to(ex, board.BLOCKED)
    assert labeled(ex) == [] and set(hold.reads) == {(W.REPO, 541), (W.REPO, 327)}


def test_a_blocked_issue_with_no_pr_goes_to_blocked_not_to_the_fill():
    hold = Hold(blockers={(W.REPO, 600): ['tangentcode/tangentswarm#431']})
    hold.node = lambda: {'labels': {'nodes': []}}  # an issue closes nothing
    ex = hold_fake(hold, kind='Issue', number=600)
    ex.run(W.Action('answered', 0, 'x', dict(node='I_x', board=board.DEFAULT.number, backlog=True)))
    assert ex.relays == [] and ex.wakes == [] and len(moved_to(ex, board.BLOCKED)) == 1
    assert not any('waits in Backlog for the fill' in d for d in ex.done)


@pytest.mark.parametrize('b, parks', [(board.DEFAULT, 0), (B, 1)], ids=['project 4', 'project 6'])
def test_a_project_6_worker_session_is_parked_project_4_is_not_resumed(b, parks, monkeypatch):
    from tangentswarm import parking
    monkeypatch.setattr(parking, 'intend', lambda *a, **k: None)
    b6 = board.Board(b.number, b.id, b.status_field, board.OPTION, [W.REPO], b.staging)
    use = board.DEFAULT if b is board.DEFAULT else b6
    ex = hold_fake(Hold(labels={'blocked'}), b=use)
    ex.head_branch = lambda n: 'fix-x'
    ex.node_kind = 'PullRequest'
    ex.hold_blocked(541, 'test')
    assert len(ex.parks) == parks and ex.relays == []
    if parks:
        assert ex.parks[0]['mode'] == 'park' and ex.parks[0]['pr'] == 541


def test_class_1_a_card_that_left_backlog_before_the_hold_is_not_moved():
    """The column is read again from the item right before the move (his next move wins)."""
    ex = hold_fake(Hold(labels={'blocked'}), live=board.IN_PROGRESS)
    ex.run(answered())
    assert ex.relays == [] and not moved_to(ex, board.BLOCKED) and labeled(ex) == []
    assert any('not Backlog: not moved' in d for d in ex.done)


def test_class_1_a_late_delivery_does_not_park_a_worker_his_newer_move_resumed(monkeypatch):
    """Codex on PR #437 (P1): on Project 6, Michal moved the card back to In Progress before the
    Needs Input -> Backlog delivery ran. The hold reads the column first: no park intent, no
    park, no label, no move."""
    from tangentswarm import parking
    intents = []
    monkeypatch.setattr(parking, 'intend', lambda *a, **k: intents.append(a))
    b6 = board.Board(6, 'P6', 'SF', board.OPTION, [W.REPO], False)
    ex = hold_fake(Hold(labels={'blocked'}), live=board.IN_PROGRESS, b=b6)
    ex.head_branch = lambda n: 'fix-x'
    ex.node_kind = 'PullRequest'
    ex.hold_blocked(541, 'test')
    assert intents == [] and ex.parks == [] and ex.calls == [] and ex.relays == []
    ex.live = board.BACKLOG  # the same hold on a card still in Backlog parks it
    ex.hold_blocked(541, 'test')
    assert len(intents) == 1 and len(ex.parks) == 1 and len(moved_to(ex, board.BLOCKED)) == 1


def test_class_5_a_duplicate_delivery_moves_and_resumes_nothing_twice():
    ex = hold_fake(Hold(labels={'blocked'}))
    ex.run(answered())
    ex.live = board.BLOCKED  # the first delivery moved it
    ex.run(answered())
    assert ex.relays == [] and len(moved_to(ex, board.BLOCKED)) == 1 and len(labeled(ex)) == 1


def test_class_3_a_failed_blocker_read_resumes_nothing_and_the_replay_decides_again():
    hold = Hold(blockers={(W.REPO, 541): RuntimeError('blocked_by read failed')})
    ex = hold_fake(hold)
    ex.run(answered())
    assert ex.relays == [] and len(ex.errors) == 1 and 'blocked_by read failed' in ex.errors[0]
    assert not moved_to(ex, board.IN_PROGRESS) and not moved_to(ex, board.BLOCKED)
    hold.blockers = {(W.REPO, 541): ['tangentcode/platform#900']}  # the replay reads it
    ex.errors = []
    ex.run(answered())
    assert ex.errors == [] and ex.relays == [] and len(moved_to(ex, board.BLOCKED)) == 1


def test_class_3_a_failed_label_write_does_not_move_the_card():
    ex = hold_fake(Hold(blockers={(W.REPO, 541): ['tangentcode/platform#900']}))
    sh = ex.sh
    ex.sh = lambda argv: _boom() if argv[:2] == ['gh', 'api'] else sh(argv)
    ex.run(answered())
    assert ex.relays == [] and not moved_to(ex, board.BLOCKED) and not moved_to(ex, board.IN_PROGRESS)


def test_class_4_a_blocker_of_the_same_number_in_another_repo_is_not_this_items():
    other = 'tangentcode/methodology'
    hold = Hold(blockers={(other, 541): ['tangentcode/methodology#1']})
    ex = hold_fake(hold)
    ex.run(answered())
    assert len(ex.relays) == 1 and not moved_to(ex, board.BLOCKED)


def test_a_board_with_no_blocked_column_keeps_the_card_and_resumes_nothing():
    nob = board.Board(6, 'P6', 'SF', {c: f'opt-{c}' for c in board.COLUMNS if c != board.BLOCKED}, [W.REPO], False)
    ex = hold_fake(Hold(labels={'blocked'}), b=nob)
    ex.queue_park = lambda *a: None
    ex.hold_blocked(541, 'test')
    assert ex.relays == [] and ex.calls == [] and any('has no Blocked column' in d for d in ex.done)


# -- an open issue in Blocked with the blocked label stays (colsweep, sanity) ----------------

def blocked_issue(n, labels=('blocked',)):
    it = issue(n, board.BLOCKED)
    it['content']['labels'] = {'nodes': [{'name': x} for x in labels]}
    return it


def test_colsweep_leaves_an_open_issue_with_the_label_in_blocked(tmp_path):
    f = SweepFake([blocked_issue(431), blocked_issue(161, labels=())])
    f.run(tmp=tmp_path / 'lock')
    assert f.moves == [(TS, 161, board.BLOCKED, board.TRIAGE)]


def test_colsweep_decide_reads_the_labels_from_the_card():
    c = colsweep.card_of(blocked_issue(431), B)
    assert c['labels'] == {'blocked'} and colsweep.decide(c) is None


def sanity_issue(n, col, labels=()):
    return dict(kind='issue', repo=TS, n=n, col=col, board=6, labels=set(labels), draft=False, branch=None,
                closes=[], state='OPEN')


def test_sanity_allows_an_issue_with_the_label_in_blocked_and_flags_one_without():
    found = sanity.check([sanity_issue(431, board.BLOCKED, {'blocked'}), sanity_issue(161, board.BLOCKED)], [])
    rules = [(f['rule'], f['n']) for f in found if f['rule'] == 'issue-in-pr-column']
    assert rules == [('issue-in-pr-column', 161)]


# tangentswarm #590, class 3: the issue label failed, so the PR gets no label and the card does not move
def test_a_failed_issue_label_leaves_the_pr_unlabeled_and_the_card_in_place():
    ex = hold_fake(Hold(blockers={(W.REPO, 327): ['tangentcode/platform#901']}))
    real = ex._sh

    def sh(argv, *a, **k):
        if '/issues/327/labels' in argv[4]:
            raise RuntimeError('label boom')
        return real(argv, *a, **k)
    ex._sh = sh
    assert ex.blocked_why(541)
    with pytest.raises(RuntimeError):
        ex.hold_blocked(541, 'test')
    assert labeled(ex) == [] and not moved_to(ex, board.BLOCKED)


# tangentswarm #590, class 1: the issue to label comes from the read of this hold, never an older one
def test_the_issue_of_an_older_hold_read_is_not_labeled():
    ex = hold_fake(Hold(blockers={(W.REPO, 327): ['tangentcode/platform#901']}))
    assert ex.blocked_why(541) and ex.blocked_issue == (W.REPO, 327)
    ex.open_blockers = lambda repo, n: []  # the blocker closed before the next read
    assert ex.blocked_why(541) == '' and ex.blocked_issue is None
    ex.hold_blocked(541, 'test')
    assert [c[4] for c in labeled(ex)] == [f'repos/{W.REPO}/issues/541/labels']
