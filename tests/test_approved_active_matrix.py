"""tangentswarm #682 (methodology #405, platform #1140): an issue moved from Triage, Inbox or
Discuss straight to Active is approved, but the launcher starts only Backlog issues. An open
issue with no open PR now goes to Backlog at once, not at the next hourly sweep.

Classes checked (AGENTS.md): 1 (the issue and its card are read again right before the move: a
card that left Active since stays), 3 (a skipped or failed move notes no success), 4 (the card
and issue reads are keyed by repo: the same number in two repos does not collide) and 5 (a
duplicate delivery moves nothing a second time).

State matrix: Project 4 and Project 6; from Triage, Inbox, Discuss (approval) and Backlog,
Blocked, Needs Input (no approval); issue open or closed; no PR, an open PR, an open PR in
another repo, more closing PRs than one read shows; card still in Active, or moved on since; a
board with flow = "manager", with and without staging (tangentswarm #1022)."""
import pytest

from tangentswarm import board, webhook as W

P4 = W.REPO
P6 = 'tangentcode/tangentswarm'


def move(b, frm, to=board.ACTIVE, kind='Issue', sender='tangentstorm', field=None):
    return {'action': 'edited', 'sender': {'login': sender},
            'projects_v2_item': {'content_node_id': 'I_x', 'project_node_id': b.id, 'content_type': kind},
            'changes': {'field_value': {'field_node_id': field or b.status_field,
                                        'from': {'id': b.option[frm], 'name': frm} if frm else None,
                                        'to': {'id': b.option[to], 'name': to}}}}


class Gh:
    def __init__(self):
        self.issues, self.cards, self.nodes, self.calls, self.reads = {}, {}, {}, [], []

    def issue(self, repo, n, state='OPEN', prs=(), total=None, col=board.ACTIVE):
        nodes = [{'number': p, 'state': 'OPEN', 'repository': {'nameWithOwner': r}} for r, p in prs]
        self.issues[(repo, n)] = {'state': state, 'closedByPullRequestsReferences': {
            'totalCount': len(nodes) if total is None else total, 'nodes': nodes}}
        if col:
            self.cards[(repo, n)] = (f'ITEM-{repo}-{n}', col)
        self.nodes['I_x'] = (repo, n, 'Issue')

    def gql(self, q, **v):
        if q == W.APPROVED_ISSUE_Q:
            key = (f"{v['owner']}/{v['name']}", v['n'])
            self.reads.append(key)
            return {'repository': {'issue': self.issues.get(key)}}
        raise AssertionError(f'unexpected query {q[:80]}')

    def sh(self, argv):
        self.calls.append(argv)
        if argv[:3] == ['gh', 'project', 'item-edit']:
            item = argv[argv.index('--id') + 1]
            for k, (it, _) in list(self.cards.items()):
                if it == item:
                    self.cards[k] = (it, board.BACKLOG)
        return ''


class Ex(W.Executor):
    def __init__(self, gh, dry=False):
        super().__init__(g={'gql': gh.gql, 'project_id': lambda: 'P', 'STATUS_FIELD': 'F'},
                         sh=gh.sh, dry=dry, wake_post=lambda payload: self.wakes.append(payload))
        self.gh, self.wakes = gh, []

    def card_direct(self, n, repo=None):
        return self.gh.cards.get((repo or self.repo, n), (None, None))

    def pr_of(self, node):
        repo, n, kind = self.gh.nodes[node]
        self.repo, self.node_kind = repo, kind
        self.board_ = board.for_repo(repo)
        return n


def run(gh, payload, dry=False):
    ex = Ex(gh, dry=dry)
    for a in W.project_move(payload):
        if a.kind == 'approved_active':
            ex.run(a)
    return ex


def edits(gh):
    return [c for c in gh.calls if c[:3] == ['gh', 'project', 'item-edit']]


# -- classify --------------------------------------------------------------------------------

@pytest.mark.parametrize('b', [board.DEFAULT, board.for_repo(P6)], ids=['P4', 'P6'])
@pytest.mark.parametrize('frm', W.APPROVE_FROM)
@pytest.mark.parametrize('sender', ['tangentstorm', 'tangentcode-minbot'])
def test_a_move_to_active_from_intake_is_an_approval_for_any_mover(b, frm, sender):
    if frm not in b.option:
        pytest.skip(f'board {b.number} has no {frm} column')
    acts = W.project_move(move(b, frm, sender=sender))
    got = [a for a in acts if a.kind == 'approved_active']
    assert len(got) == 1 and got[0].args == {'node': 'I_x', 'board': b.number}
    assert 'skip' not in [a.kind for a in acts]


@pytest.mark.parametrize('payload', [
    move(board.DEFAULT, board.BACKLOG),                     # the launcher's own move
    move(board.DEFAULT, board.BLOCKED),                     # the unblock step's move
    move(board.DEFAULT, board.NEEDS_INPUT),                 # an answer (#176)
    move(board.DEFAULT, board.TRIAGE, to=board.BACKLOG),    # approved into Backlog already
    move(board.DEFAULT, board.TRIAGE, kind='PullRequest'),  # a PR card
    move(board.DEFAULT, board.TRIAGE, kind='DraftIssue'),   # a draft issue has no repo
    move(board.DEFAULT, board.TRIAGE, field='PVTSSF_other'),  # another field
])
def test_no_approval_action_for_other_moves(payload):
    assert 'approved_active' not in [a.kind for a in W.project_move(payload)]


# -- the move --------------------------------------------------------------------------------

@pytest.mark.parametrize('repo', [P4, P6])
def test_an_open_issue_with_no_pr_moved_triage_to_active_ends_in_backlog(repo):
    """Done when, 1: no sweep runs; the board event alone puts the card in Backlog."""
    gh = Gh()
    gh.issue(repo, 1140)
    ex = run(gh, move(board.for_repo(repo), board.TRIAGE))
    assert ex.errors == [] and ex.wakes == []
    assert gh.cards[(repo, 1140)][1] == board.BACKLOG
    assert len(edits(gh)) == 1 and gh.reads == [(repo, 1140)]
    assert any('moved to Backlog for the launcher' in d for d in ex.done)


@pytest.mark.parametrize('prs, total', [
    (((P4, 1146),), None),                   # an open PR closes it
    ((('tangentcode/methodology', 9),), None),  # an open PR of another repo closes it
    ((), 1),                                 # more PRs than the read shows: left alone
])
def test_an_active_issue_that_an_open_pr_closes_is_left_alone(prs, total):
    """Done when, 2."""
    gh = Gh()
    gh.issue(P4, 976, prs=prs, total=total)
    ex = run(gh, move(board.DEFAULT, board.TRIAGE))
    assert ex.errors == [] and edits(gh) == []
    assert gh.cards[(P4, 976)][1] == board.ACTIVE
    assert any('closes it: left in Active' in d for d in ex.done)


@pytest.mark.parametrize('frm', W.APPROVE_FROM)
@pytest.mark.parametrize('staging', [False, True])
@pytest.mark.parametrize('flow, col', [(board.FLOW_MANAGER, board.ACTIVE), (board.FLOW_SWARM, board.BACKLOG)])
def test_a_manager_board_keeps_its_card_in_active(monkeypatch, flow, col, staging, frm):
    """tangentswarm #1022: the vid board's cards went to Backlog although its bot runs its flow."""
    vid = 'tangentcode/vid-test'
    b = board.Board(913, 'PVT_913', 'F913', {c: f'o913-{c}' for c in board.COLUMNS}, [vid], staging, flow=flow)
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, b])
    gh = Gh()
    gh.issue(vid, 21)
    ex = run(gh, move(b, frm))
    assert ex.errors == [] and gh.cards[(vid, 21)][1] == col
    assert len(edits(gh)) == (0 if flow == board.FLOW_MANAGER else 1)
    assert any('starts its own workers: left in Active' in d for d in ex.done) == (flow == board.FLOW_MANAGER)


def test_a_closed_issue_is_left_alone():
    gh = Gh()
    gh.issue(P4, 5, state='CLOSED')
    ex = run(gh, move(board.DEFAULT, board.TRIAGE))
    assert edits(gh) == [] and any('not open' in d for d in ex.done)


@pytest.mark.parametrize('col', [board.BACKLOG, board.IN_PROGRESS, board.TRIAGE, None])
def test_a_card_that_left_active_before_the_action_stays(col):
    """Class 1: a newer move (or the launcher) took the card on between the event and the action."""
    gh = Gh()
    gh.issue(P4, 7, col=col)
    ex = run(gh, move(board.DEFAULT, board.TRIAGE))
    assert edits(gh) == [] and ex.errors == []
    assert any('not moved' in d for d in ex.done)


def test_a_duplicate_delivery_moves_once():
    """Class 5: the same event twice."""
    gh = Gh()
    gh.issue(P4, 8)
    run(gh, move(board.DEFAULT, board.TRIAGE))
    ex = run(gh, move(board.DEFAULT, board.TRIAGE))
    assert len(edits(gh)) == 1 and gh.cards[(P4, 8)][1] == board.BACKLOG
    assert any('not moved' in d for d in ex.done)


def test_the_same_number_in_two_repos_does_not_collide():
    """Class 4: P4 #12 has a PR, P6 #12 has none: only P6 #12 moves."""
    gh = Gh()
    gh.issue(P4, 12, prs=((P4, 99),))
    gh.issue(P6, 12)
    run(gh, move(board.for_repo(P6), board.TRIAGE))
    assert gh.cards[(P6, 12)][1] == board.BACKLOG and gh.cards[(P4, 12)][1] == board.ACTIVE
    assert gh.reads == [(P6, 12)]


def test_an_unreadable_issue_is_left_in_active():
    gh = Gh()
    gh.issue(P4, 13)
    del gh.issues[(P4, 13)]
    ex = run(gh, move(board.DEFAULT, board.TRIAGE))
    assert edits(gh) == [] and any('cannot be read' in d for d in ex.done)


def test_a_failed_read_moves_nothing_and_records_no_success():
    """Class 3: the read raises: no move, no success note; the sweep or a replay tries again."""
    gh = Gh()
    gh.issue(P4, 14)
    def boom(q, **v):
        raise RuntimeError('gh down')
    gh.gql = boom
    ex = run(gh, move(board.DEFAULT, board.TRIAGE))
    assert edits(gh) == [] and ex.errors
    assert not any('moved to Backlog' in d for d in ex.done)


def test_a_dry_run_moves_nothing():
    gh = Gh()
    gh.issue(P4, 15)
    ex = run(gh, move(board.DEFAULT, board.TRIAGE), dry=True)
    assert edits(gh) == [] and gh.cards[(P4, 15)][1] == board.ACTIVE
    assert any('would move' in d for d in ex.done)
    assert not any('moved to Backlog for the launcher' in d for d in ex.done)


# -- a rate-limited move must not undo a newer move (Codex on PR #687) -----------------------

LIMIT = 'gh project item-edit: API rate limit exceeded for user ID 1'


class LimitedGh(Gh):
    """The first card edit is rate-limited, and during it someone moves the card to moved_to."""
    def __init__(self, moved_to):
        super().__init__()
        self.moved_to, self.limited = moved_to, False

    def gql(self, q, **v):
        if q == board.ITEM_COL_Q:
            col = next(c for it, c in self.cards.values() if it == v['id'])
            return {'node': {'fieldValueByName': {'name': col}}}
        return super().gql(q, **v)

    def sh(self, argv):
        if argv[:3] == ['gh', 'project', 'item-edit'] and not self.limited:
            self.limited = True
            self.calls.append(argv)
            item = argv[argv.index('--id') + 1]
            for k, (it, _) in list(self.cards.items()):
                if it == item:
                    self.cards[k] = (it, self.moved_to)
            raise RuntimeError(LIMIT)
        return super().sh(argv)


@pytest.mark.parametrize('moved_to', [board.BLOCKED, board.DEFERRED, board.TRIAGE])
def test_a_rate_limited_move_does_not_undo_a_newer_hold(moved_to):
    """Codex on PR #687: the Backlog move is rate-limited, and the card goes to Blocked during
    the call. The retry starts from Active (what the handler read), so it does not move it."""
    gh = LimitedGh(moved_to)
    gh.issue(P4, 20)
    ex = run(gh, move(board.DEFAULT, board.TRIAGE))
    assert len(edits(gh)) == 1 and gh.cards[(P4, 20)][1] == moved_to
    assert not any('moved to Backlog for the launcher' in d for d in ex.done)


def test_a_rate_limited_move_of_a_card_still_in_active_is_tried_again():
    gh = LimitedGh(board.ACTIVE)
    gh.issue(P4, 21)
    ex = run(gh, move(board.DEFAULT, board.TRIAGE))
    assert len(edits(gh)) == 2 and gh.cards[(P4, 21)][1] == board.BACKLOG and ex.errors == []


# the neighbors: every Executor move after a fresh column check names that column as frm

def _spy(monkeypatch):
    seen = []
    monkeypatch.setattr(board, 'move_card', lambda *a, **kw: seen.append((a[2], kw.get('frm'))))
    return seen


def test_backlog_to_work_names_backlog_as_frm(monkeypatch):
    seen, gh = _spy(monkeypatch), Gh()
    gh.issue(P4, 30, col=board.BACKLOG)
    ex = Ex(gh)
    ex.repo, ex.board_ = P4, board.DEFAULT
    ex.backlog_to_work(30)
    assert seen == [(board.IN_PROGRESS, board.BACKLOG)]


def test_hold_blocked_names_backlog_as_frm(monkeypatch):
    seen, gh = _spy(monkeypatch), Gh()
    gh.issue(P4, 31, col=board.BACKLOG)
    ex = Ex(gh)
    ex.repo, ex.board_, ex.node_kind = P4, board.DEFAULT, 'Issue'
    ex.hold_blocked(31, 'test')
    assert seen == [(board.BLOCKED, board.BACKLOG)]


def test_answer_by_comment_names_needs_input_as_frm(monkeypatch):
    seen, gh = _spy(monkeypatch), Gh()
    gh.issue(P4, 32, col=board.NEEDS_INPUT)
    ex = Ex(gh)
    ex.repo, ex.board_, ex.node_kind = P4, board.DEFAULT, 'PullRequest'
    ex.older_than_question = lambda n, created: None
    ex.deliver_answer = lambda n, text, body=None: (True, 'relayed')
    ex.answer_by_comment(W.Action('issue_comment', 32, args={'body': 'yes', 'url': 'u'}), None)
    assert seen == [(board.IN_PROGRESS, board.NEEDS_INPUT)]
