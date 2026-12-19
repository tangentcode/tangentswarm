"""State matrix of the Project 6 back-to-rework path (tangentswarm #408, matrix rule #243).

tangentswarm #408: a Project 6 PR sat in Auto Review with a conflict with main and an open
Codex thread, and the board pass only logged "stays in Auto Review" every pass. Now the
MinBot check (boardflow.minbot_repo) sends such a PR back to rework, as the platform's
Advance.back_to_rework does: the findings go to its Claude (slots.tell_p6, which resumes a
parked session), or are kept for it (parking.hold_wake); then the card goes to In Progress.

Each row is one reachable cell: the board (Project 4 with staging, Project 6 without), the
Auto Review column (empty, partly full, full over two pages), the PRs at the head of Ready
(unlabeled, human-review), the label of the Auto Review PR, the rework reason (conflict,
Codex thread on the head, none), the repo (tangentswarm, methodology) and whether a Claude
took the relay. The board pass reads no feature flag, so there is no flag axis here.
"""
import pytest

from tangentswarm import advance as A, board, boardflow, boards, p6launch, parking, slots, tick
from test_advance import head_thread
from test_boardflow_matrix import Gql, node
from test_boards import B6, TS, gate_cols
from test_webhook import codex_pr

AR, HR, RD, IP = board.AUTO_REVIEW, board.HUMAN_REVIEW, board.READY, board.IN_PROGRESS
METH = 'tangentcode/methodology'
H = 'h' * 40
REAL_OPEN_PRS, REAL_ITEM_CARD, boards_pr_item = boards.open_prs, boards.item_card, boards.pr_item


def det(n, **kw):
    """A codex_details read of PR n at head H: clean, mergeable, unless kw overrides it."""
    d = dict(codex_pr(H, clean=True), number=n, state='OPEN', isDraft=False, mergeable='MERGEABLE', body='',
             baseRefName='main', headRefName=f'b{n}')
    d.update(kw)
    return d


CONFLICT = {'mergeable': 'CONFLICTING'}
THREAD = {'reviewThreads': {'nodes': [head_thread(commit=H, body='P1: the lock is not held')]}}


class World:
    """The fakes: the board, the PR reads (keyed by repo and number), the relay and the kept relays."""

    def __init__(self, monkeypatch, nodes, reads=None, later=None, take=True, move_fails=0):
        self.adv, _ = gate_cols(monkeypatch, {})
        monkeypatch.setattr(boards, 'open_prs', REAL_OPEN_PRS)
        monkeypatch.setattr(boards, 'item_card', REAL_ITEM_CARD)
        monkeypatch.setattr(boards, 'pr_item', boards_pr_item)
        self.gql = Gql(nodes, later)
        self.adv.g = {'gql': self.gql}
        self.reads = reads or {}
        self.take, self.move_fails = take, move_fails
        self.relays, self.kept, self.moved, self.during = [], [], [], None
        monkeypatch.setattr(A, 'codex_details', lambda gql, n, repo=None: self.reads.get((repo, n)) or det(n))
        monkeypatch.setattr(slots, 'tell_p6', self.tell)
        monkeypatch.setattr(parking, 'hold_wake', self.hold)
        monkeypatch.setattr(board, 'move_card', self.move)
        # tangentswarm #474: a PR with no worker gets one, keyed by the PR; a taken relay means a worker
        self.launched = []
        monkeypatch.setattr(boardflow, 'has_worker', lambda repo, n, branch: self.take)
        monkeypatch.setattr(p6launch, 'queue_pr', lambda repo, n, title, brief, **kw:
                            self.launched.append((repo, n, brief)))

    def tell(self, repo, n, branch, text, keep=False):
        assert keep  # tangentswarm #335: a relay that meets a busy prompt is kept by tell_p6
        self.relays.append((repo, n, branch, text))
        if self.during:
            self.during(self)
        return (True, 'sent') if self.take else (False, 'no live Claude on the branch')

    def hold(self, repo, n, branch, text=None, why=''):
        self.kept.append((repo, n, branch))
        return True

    def move(self, g, item, col, sh=None, n=None, b=None, repo=None, frm=None, **kw):
        if self.move_fails:
            self.move_fails -= 1
            raise RuntimeError('rate limited')
        self.moved.append((item, frm, col, repo))


READY_HEAD = [node(30, RD), node(31, RD, ['human-review'])]
FULL = [40, 41, 42, 43, 44, 45]
FULL_READS = {(TS, 40): det(40, **CONFLICT), (TS, 41): det(41, **THREAD), (TS, 43): det(43, **CONFLICT)}

# (cell, board, board nodes, reads, a Claude takes it, passed, moves (item, to), relays (repo, n), kept (repo, n))
ROWS = [
    ('p4 staging board: no check, no relay', board.DEFAULT, [node(40, AR)], {(TS, 40): det(40, **CONFLICT)},
     True, [], [], [], []),
    ('p6 auto review empty, ready head unlabeled and human-review', B6, READY_HEAD, {}, True, [], [], [], []),
    ('p6 partly full, unlabeled conflict -> in progress', B6, [node(40, AR)] + READY_HEAD,
     {(TS, 40): det(40, **CONFLICT)}, True, [], [('I40', IP)], [(TS, 40)], []),
    ('p6 partly full, human-review conflict -> in progress, not human review', B6,
     [node(40, AR, ['human-review'])], {(TS, 40): det(40, **CONFLICT)}, True, [], [('I40', IP)], [(TS, 40)], []),
    ('p6 codex thread on the head -> in progress', B6, [node(40, AR)], {(TS, 40): det(40, **THREAD)},
     True, [], [('I40', IP)], [(TS, 40)], []),
    ('p6 conflict and a codex thread: one relay, conflict first', B6, [node(40, AR)],
     {(TS, 40): det(40, **CONFLICT, **THREAD)}, True, [], [('I40', IP)], [(TS, 40)], []),
    ('p6 conflict, no live claude: the relay is kept, the card moves', B6, [node(40, AR)],
     {(TS, 40): det(40, **CONFLICT)}, False, [], [('I40', IP)], [(TS, 40)], [(TS, 40)]),
    ('p6 conflict with an open question for michal: stays', B6, [node(40, AR)],
     {(TS, 40): det(40, body='## Questions for Michal\n1. which way?', **CONFLICT)}, True, [], [], [], []),
    ('p6 draft conflict: skipped by the pass', B6, [node(40, AR, draft=True)], {(TS, 40): det(40, **CONFLICT)},
     True, [], [], [], []),
    ('p6 conflict, head moved after the card read: stays', B6, [node(40, AR)],
     {(TS, 40): det(40, headRefOid='g' * 40, **CONFLICT)}, True, [], [], [], []),
    ('p6 outdated codex thread of an older head: no rework', B6, [node(40, AR)],
     {(TS, 40): det(40, reviewThreads={'nodes': [head_thread(commit='o' * 40, outdated=True)]})},
     True, [40], [('I40', RD)], [], []),
    ('p6 ci red only: stays, no relay', B6, [node(40, AR)], {}, True, None, [], [], []),
    ('p6 methodology conflict: relayed in its own repo', B6, [node(40, AR, repo=METH)],
     {(METH, 40): det(40, **CONFLICT)}, True, [], [('I40', IP)], [(METH, 40)], []),
    ('p6 full over two pages, mixed labels and reasons', B6,
     [node(n, AR, ['human-review'] if n % 2 else []) for n in FULL] + READY_HEAD, FULL_READS, True,
     [42, 44, 45], [('I40', IP), ('I41', IP), ('I42', RD), ('I43', IP), ('I44', RD), ('I45', HR)],
     [(TS, 40), (TS, 41), (TS, 43)], []),
]


@pytest.mark.parametrize('cell,b,nodes,reads,take,passed,moves,relays,kept', ROWS, ids=[r[0] for r in ROWS])
def test_rework_matrix(monkeypatch, cell, b, nodes, reads, take, passed, moves, relays, kept):
    w = World(monkeypatch, nodes, reads, take=take)
    if passed is None:  # the CI-red cell
        monkeypatch.setattr(A, 'check_runs', lambda h, repo=None: [{'name': 't', 'status': 'completed',
                                                                   'conclusion': 'failure'}])
        passed = []
    assert boardflow.board_pass(w.adv, b) == passed
    assert [(m[0], m[2]) for m in w.moved] == moves and all(m[1] == AR for m in w.moved)
    assert all(m[3] == (METH if 'methodology' in cell else TS) for m in w.moved if m[2] == IP)
    assert [(r[0], r[1]) for r in w.relays] == relays
    assert all(r[2] == f'b{r[1]}' for r in w.relays)  # the PR's head branch finds its worker
    assert [(k[0], k[1]) for k in w.kept] == kept
    if moves and not relays and passed == []:
        assert any('stays in Auto Review' in x for x in w.adv.lines)


def test_the_relay_goes_once_per_head_even_when_the_move_fails(monkeypatch):
    """Class 3 and 5: a failed move leaves the card in Auto Review; the next pass moves it and
    does not send the relay again (the key is set after the relay went in)."""
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, **CONFLICT)}, move_fails=1)
    with pytest.raises(RuntimeError):
        boardflow.board_pass(w.adv, B6)
    assert len(w.relays) == 1 and w.moved == []
    boardflow.board_pass(w.adv, B6)
    assert len(w.relays) == 1 and [(m[0], m[2]) for m in w.moved] == [('I40', IP)]


def test_a_new_head_gets_a_new_relay(monkeypatch):
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, **CONFLICT)})
    boardflow.board_pass(w.adv, B6)
    g = 'g' * 40
    w.gql.nodes[0]['content']['headRefOid'] = g
    w.reads[(TS, 40)] = det(40, headRefOid=g, **CONFLICT)
    boardflow.board_pass(w.adv, B6)
    assert len(w.relays) == 2


def test_a_relay_that_neither_went_in_nor_was_kept_records_nothing(monkeypatch):
    """Class 3: no branch to find the worker or keep the relay: no key, no move. The next pass
    (the branch known now) sends it."""
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, headRefName='', **CONFLICT)}, take=False)
    w.gql.nodes[0]['content']['headRefName'] = ''
    boardflow.board_pass(w.adv, B6)
    assert w.moved == [] and w.kept == [] and 'stays in Auto Review' in w.adv.lines[-1]
    assert not any(k.startswith('p6-rework:') for k in tick.State(tick.STATE_DIR / 'state.json').data['done'])
    w.take = True
    w.reads[(TS, 40)] = det(40, **CONFLICT)
    boardflow.board_pass(w.adv, B6)
    assert len(w.relays) == 2 and [(m[0], m[2]) for m in w.moved] == [('I40', IP)]


def test_the_same_number_in_two_repos_does_not_collide(monkeypatch):
    """Class 4: tangentswarm#40 and methodology#40 at the same head each get their relay."""
    nodes = [node(40, AR), dict(node(40, AR, repo=METH), id='J40')]
    w = World(monkeypatch, nodes, {(TS, 40): det(40, **CONFLICT), (METH, 40): det(40, **CONFLICT)})
    boardflow.board_pass(w.adv, B6)
    assert sorted((r[0], r[1]) for r in w.relays) == [(METH, 40), (TS, 40)]
    assert sorted((m[0], m[3]) for m in w.moved) == [('I40', TS), ('J40', METH)]


def test_the_minbot_event_sends_a_conflict_back_to_rework(monkeypatch):
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, **CONFLICT)})
    assert boardflow.minbot_repo(w.adv, 40, TS) is False
    assert [(m[0], m[2]) for m in w.moved] == [('I40', IP)] and 'NEEDS_REWORK' in w.adv.lines[-1]


def test_a_dry_run_sends_and_moves_nothing(monkeypatch):
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, **CONFLICT)})
    w.adv.dry = True
    boardflow.board_pass(w.adv, B6)
    assert w.relays == [] and w.moved == [] and 'would send' in w.adv.lines[-1]


def test_the_project_6_texts_say_rebase_and_name_the_repo():
    text = boardflow.conflict_text(METH, 40, H)
    assert 'git rebase origin/main' in text and 'Do not merge main' in text and METH in text
    t = A.thread_rework_text(40, H, [head_thread(commit=H)], repo=METH)
    assert f'gh pr view 40 -R {METH}' in t and 'follow your brief' in t
    assert 'gh pr view 40 --comments' in A.thread_rework_text(40, H, [head_thread(commit=H)])  # platform: unchanged


def to_col(col):
    def act(w):
        w.gql.nodes[0]['fieldValueByName']['optionId'] = B6.option[col]
    return act


def push(w):
    w.gql.nodes[0]['content']['headRefOid'] = 'g' * 40


def drop(w):
    w.gql.nodes.clear()


# (cell, what happens while the relay waits for the worker): Codex on PR #423, class 1
DURING_ROWS = [
    ('michal moves the card to blocked', to_col(board.BLOCKED)),  # #432/#437: Parked renamed to Blocked
    ('the worker moves the card to needs input', to_col(board.NEEDS_INPUT)),
    ('the card goes to ready by hand', to_col(RD)),
    ('the worker pushes a new head', push),
    ('the card leaves the board', drop),
]


@pytest.mark.parametrize('cell,during', DURING_ROWS, ids=[r[0] for r in DURING_ROWS])
def test_a_card_that_changed_during_the_relay_is_not_moved(monkeypatch, cell, during):
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, **CONFLICT)})
    w.during = during
    boardflow.board_pass(w.adv, B6)
    assert len(w.relays) == 1 and w.moved == []
    assert 'the card changed during the relay' in w.adv.lines[-1]
    assert w.gql.items == ['I40', 'I40'] if w.gql.nodes else True  # read before the check and after the relay


def test_a_conflict_with_a_dependency_base_names_that_base(monkeypatch):
    """Codex on PR #423: a PR that targets the branch of the PR it builds on conflicts with that
    branch; the feedback says rebase on it, never on main."""
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, baseRefName='dep-branch', **CONFLICT)})
    boardflow.board_pass(w.adv, B6)
    text = w.relays[0][3]
    assert 'git rebase origin/dep-branch' in text and 'origin/main' not in text
    assert 'conflicts with dep-branch' in w.adv.lines[-1]


def badge_thread(prio, title, commit=H, resolved=False, outdated=False):
    """A Codex thread with the real priority badge (codexrounds.finding_line reads it)."""
    t = head_thread(commit=commit, outdated=outdated, tid=f'T-{title}',
                    body=f'**<sub><sub>![{prio} Badge](https://img.shields.io/badge/{prio}-red)</sub></sub>  {title}**')
    t['isResolved'] = resolved
    return t


# tangentswarm #583: the rework relay of open Codex threads names the P0/P1 classes of the PR so far.
# (cell, repo, labels, threads, the titles the class line names (None: no class line))
CLASS_ROWS = [
    ('p6 tangentswarm unlabeled, p1 thread on the head: class line', TS, [],
     [badge_thread('P1', 'Claim kept on a failed move')], ['Claim kept on a failed move']),
    ('p6 methodology human-review, p1 on the head and a resolved p0 of an older head: both named', METH,
     ['human-review'], [badge_thread('P1', 'Stale answer routed'),
                        badge_thread('P0', 'Legacy brief not seen', commit='o' * 40, resolved=True, outdated=True)],
     ['Stale answer routed', 'Legacy brief not seen']),
    ('p6 tangentswarm p2 thread only: no class line', TS, [], [badge_thread('P2', 'A small case')], None),
]


@pytest.mark.parametrize('cell,repo,labels,threads,named', CLASS_ROWS, ids=[r[0] for r in CLASS_ROWS])
def test_rework_class_line_matrix(monkeypatch, cell, repo, labels, threads, named):
    w = World(monkeypatch, [node(40, AR, labels, repo=repo)],
              {(repo, 40): det(40, reviewThreads={'nodes': threads})})
    boardflow.board_pass(w.adv, B6)
    assert [(r[0], r[1]) for r in w.relays] == [(repo, 40)]
    assert [(m[0], m[2]) for m in w.moved] == [('I40', IP)]
    text = w.relays[0][3]
    if named is None:
        assert 'CLASS RULE' not in text
    else:
        assert 'CLASS RULE' in text and all(t in text for t in named)
