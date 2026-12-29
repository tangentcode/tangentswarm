"""tangentswarm #495: new work in Backlog, or a fast-track label on an open issue of the
board, runs the board's fill at once. Before, the webhook logged a skip, and the fill waited
for an unrelated event (platform #900 waited one hour with free slots).

State matrix (the cells this change can reach):
- board: Project 4 (platform, with staging: the cascade), Project 6 (tangentswarm and
  methodology: the Backlog pull of swarm-promoted), and a manager board (no fill);
- the event: a Status change into Backlog from each other column, a card added already in
  Backlog (a Status edit from no value), and a fast-track label on an issue;
- the sender of the move: Michal, a bot, the board's own workflow;
- the card of a labeled issue, read at the action: each open column, Done, Canceled, none.
The webhook reads no column count, no PR at the head of Ready and no feature flag: the fill
that it asks for counts the slots itself.
"""
import pytest

from tangentswarm import advance, board, p6merge, promoted as P, webhook as W

advance_queue_cascade = advance.queue_cascade  # the real one (conftest replaces it in every test)

MINBOT = 'tangentcode-minbot[bot]'
WORKFLOW = 'github-project-automation[bot]'
P4 = W.REPO
P6 = ('tangentcode/tangentswarm', 'tangentcode/methodology')
REPOS = (P4,) + P6
SENDERS = (W.MICHAL, MINBOT, WORKFLOW)
ADDED = None  # the "from" of a card added to the board already in Backlog
OTHER_COLS = tuple(c for c in board.COLUMNS if c != board.BACKLOG)


def move(frm, to, b, who=W.MICHAL, kind='Issue', field=None):
    return {'action': 'edited', 'sender': {'login': who},
            'projects_v2_item': {'content_node_id': 'I_x', 'project_node_id': b.id, 'content_type': kind},
            'changes': {'field_value': {'field_node_id': field or b.status_field,
                                        'from': {'id': b.option[frm], 'name': frm} if frm else None,
                                        'to': {'id': b.option[to], 'name': to}}}}


def labeled(repo, n=900, label='fast-track', state='open', action='labeled'):
    return {'action': action, 'repository': {'full_name': repo}, 'label': {'name': label},
            'issue': {'number': n, 'state': state}}


class Ex(W.Executor):
    """An executor with a fake cascade queue, a fake pull request file and a fake card read."""
    def __init__(self, col=board.BACKLOG, pull_ok=True):
        super().__init__(g={}, sh=lambda argv: '', cascade=lambda: self.cascades.append(1) or 'queued',
                         enqueue=lambda argv, by='': self.queued.append(argv[1:]))
        self.cascades, self.queued, self.pulls, self.reads = [], [], [], []
        self.col, self.pull_ok = col, pull_ok
        self.request_pull = lambda why: self.pulls.append(why) or self.pull_ok

    def card(self, n):
        self.reads.append((self.repo, n))
        return ('ITEM', self.col) if self.col else (None, None)


@pytest.fixture(autouse=True)
def no_flag(monkeypatch):
    monkeypatch.setattr(advance, 'flag_rerun', lambda by='': None)


def run(event, payload, ex=None):
    """Classify one delivery and run its fill actions (the other kinds have their own tests)."""
    ex = ex or Ex()
    acts = W.classify(event, payload, poke=False)
    for i, a in enumerate(acts):
        if a.kind in ('fill', 'cascade', 'skip'):
            ex.action_i = i
            ex.run(a)
    assert ex.errors == []
    return ex, acts


def fills(ex, repo):
    """How many fills the executor asked for: cascades on Project 4, Backlog pulls on Project 6.
    (On Project 6 a 'cascade' action is the board's promote pass, which starts no Backlog work.)"""
    if repo == P4:
        assert ex.pulls == [] and ex.queued == []
        return len(ex.cascades)
    assert ex.cascades == []
    return len(ex.pulls)


# -- rule 1 and 2: a Status change into Backlog, also of a card added already in Backlog ------

# (repo, from column, sender)
MOVE_MATRIX = [(repo, frm, who) for repo in REPOS for frm in (ADDED,) + OTHER_COLS for who in SENDERS]


@pytest.mark.parametrize('repo,frm,who', MOVE_MATRIX)
def test_a_card_that_comes_into_backlog_runs_the_fill_once(repo, frm, who):
    b = board.for_repo(repo)
    ex, acts = run('projects_v2_item', move(frm, board.BACKLOG, b, who=who))
    assert fills(ex, repo) == 1, [a.as_dict() for a in acts]
    if repo == P4:  # the staging board's own cascade rule and the new rule never both queue
        assert len([a for a in acts if a.kind in ('fill', 'cascade')]) == 1


@pytest.mark.parametrize('repo', REPOS)
@pytest.mark.parametrize('to', OTHER_COLS)
def test_a_move_into_another_column_is_no_backlog_fill(repo, to):
    b = board.for_repo(repo)
    acts = W.classify('projects_v2_item', move(board.TRIAGE if to != board.TRIAGE else board.INBOX, to, b), poke=False)
    assert 'fill' not in [a.kind for a in acts]


@pytest.mark.parametrize('repo', REPOS)
@pytest.mark.parametrize('payload', [
    lambda b: move(board.TRIAGE, board.BACKLOG, b, kind='PullRequest'),
    lambda b: move(board.TRIAGE, board.BACKLOG, b, kind='DraftIssue'),
    lambda b: move(board.BACKLOG, board.BACKLOG, b),
    lambda b: move(board.TRIAGE, board.BACKLOG, b, field='PVTSSF_other'),
    lambda b: {**move(board.TRIAGE, board.BACKLOG, b), 'action': 'created'},
    lambda b: {**move(board.TRIAGE, board.BACKLOG, b), 'action': 'reordered'},
    lambda b: {**move(board.TRIAGE, board.BACKLOG, b),
               'projects_v2_item': {'content_node_id': 'I_x', 'project_node_id': 'PVT_other'}},
])
def test_no_fill_for_a_pr_card_a_draft_issue_another_field_or_another_project(repo, payload):
    ex, acts = run('projects_v2_item', payload(board.for_repo(repo)))
    assert 'fill' not in [a.kind for a in acts] and fills(ex, repo) == 0


def test_a_payload_without_a_content_type_still_fills():
    p = move(board.TRIAGE, board.BACKLOG, board.DEFAULT)
    del p['projects_v2_item']['content_type']
    assert fills(run('projects_v2_item', p)[0], P4) == 1


def test_michals_answer_by_a_move_to_backlog_keeps_its_answer_and_fills():
    acts = W.classify('projects_v2_item', move(board.NEEDS_INPUT, board.BACKLOG, board.DEFAULT), poke=False)
    assert [a.kind for a in acts] == ['answered', 'fill']


def test_a_project_6_card_that_leaves_in_progress_for_backlog_parks_first_then_fills():
    b = board.for_repo(P6[0])
    acts = W.classify('projects_v2_item', move(board.IN_PROGRESS, board.BACKLOG, b, who=MINBOT), poke=False)
    assert [a.kind for a in acts] == ['park', 'backlog_hold', 'fill']  # tangentswarm #898: the hold before the fill


# -- rule 3: a fast-track label on an open issue of the board ----------------------------------

OPEN_COLS = tuple(c for c in board.COLUMNS if c not in (board.DONE, board.CANCELED))
# (repo, the card's column at the action, a fill is asked for)
LABEL_MATRIX = [(repo, col, col in OPEN_COLS) for repo in REPOS
                for col in OPEN_COLS + (board.DONE, board.CANCELED, None)]


@pytest.mark.parametrize('repo,col,want', LABEL_MATRIX)
def test_a_fast_track_label_fills_only_for_an_open_card_read_at_the_action(repo, col, want):
    ex, acts = run('issues', labeled(repo), Ex(col=col))
    assert [a.kind for a in acts] == ['fill'] and ex.reads == [(repo, 900)]
    assert fills(ex, repo) == (1 if want else 0)
    if not want:
        assert any('no fill' in d for d in ex.done)


@pytest.mark.parametrize('repo', REPOS)
@pytest.mark.parametrize('label', ['fast-track', 'Fast Track', 'high-priority'])
def test_every_fast_track_label_name_counts(repo, label):
    assert board.is_fast_track([label])
    assert fills(run('issues', labeled(repo, label=label))[0], repo) == 1


@pytest.mark.parametrize('repo', REPOS)
@pytest.mark.parametrize('payload', [
    lambda r: labeled(r, label='bug'),
    lambda r: labeled(r, state='closed'),
    lambda r: labeled(r, action='unlabeled'),
    lambda r: {'action': 'labeled', 'repository': {'full_name': r}, 'issue': {'number': 900, 'state': 'open'}},
])
def test_another_label_a_closed_issue_or_a_label_removal_is_no_fill(repo, payload):
    ex, acts = run('issues', payload(repo))
    assert [a.kind for a in acts] == ['skip'] and fills(ex, repo) == 0 and ex.reads == []


def test_a_label_on_an_issue_of_a_repo_with_no_board_is_skipped():
    ex, acts = run('issues', labeled('tangentcode/other'))
    assert [a.kind for a in acts] == ['skip'] and ex.cascades == [] and ex.pulls == []


def test_a_pr_label_is_still_skipped():
    p = {'action': 'labeled', 'repository': {'full_name': P4}, 'label': {'name': 'fast-track'},
         'pull_request': {'number': 7, 'base': {'ref': 'main'}}}
    assert [a.kind for a in W.classify('pull_request', p, poke=False)] == ['skip']


# -- the boards ------------------------------------------------------------------------------

def manager_board():
    opts = {c: f'opt-{c}' for c in board.COLUMNS}
    return board.Board(9, 'PVT_nine', 'F9', opts, ['tangentcode/managed'], False, flow=board.FLOW_MANAGER)


@pytest.mark.parametrize('event', ['move', 'label'])
def test_a_manager_board_starts_its_own_workers(monkeypatch, event):
    b = manager_board()
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, b])
    ex, acts = run(*(('projects_v2_item', move(board.TRIAGE, board.BACKLOG, b)) if event == 'move'
                     else ('issues', labeled('tangentcode/managed'))))
    assert [a.kind for a in acts] == ['fill']
    assert ex.cascades == [] and ex.pulls == [] and ex.queued == []
    assert any('starts its own workers' in d for d in ex.done)


@pytest.mark.parametrize('repo', REPOS)
def test_a_dry_run_asks_for_nothing(repo):
    ex = Ex()
    ex.dry = True
    for event, payload in (('projects_v2_item', move(board.TRIAGE, board.BACKLOG, board.for_repo(repo))),
                           ('issues', labeled(repo))):
        run(event, payload, ex)
    assert fills(ex, repo) == 0 and len([d for d in ex.done if d.startswith('would ')]) == 2


# -- class 3: the outcome, not the attempt ------------------------------------------------------

@pytest.mark.parametrize('repo', P6)
def test_a_pull_request_that_was_not_written_is_not_recorded_as_asked(repo):
    ex, _ = run('issues', labeled(repo), Ex(pull_ok=False))
    assert len(ex.pulls) == 1 and ex.steps == set()
    assert any('NOT asked for' in d for d in ex.done)
    ex.pull_ok = True
    ex.steps_before = set(ex.steps)  # the replay of the delivery: nothing was done before
    run('issues', labeled(repo), ex)
    assert len(ex.pulls) == 2 and len(ex.steps) == 1


# -- class 4: keys by repo ------------------------------------------------------------------------

def test_the_same_issue_number_in_two_repos_asks_twice():
    ex = Ex()
    run('issues', labeled(P6[0], n=12), ex)
    ex.steps_before = set(ex.steps)  # as if a held run of P6[0]#12 did its step
    run('issues', labeled(P6[1], n=12), ex)
    assert len(ex.pulls) == 2 and {k.split(':', 2)[2] for k in ex.steps} == {f'{P6[0]}#12', f'{P6[1]}#12'}


# -- class 5: duplicate and replayed events -----------------------------------------------------

@pytest.mark.parametrize('repo', REPOS)
def test_a_replay_of_a_delivery_whose_fill_was_asked_for_does_not_ask_again(repo):
    ex, _ = run('issues', labeled(repo))
    assert fills(ex, repo) == 1
    ex.steps_before = set(ex.steps)
    run('issues', labeled(repo), ex)
    assert fills(ex, repo) == 1


def test_two_deliveries_of_one_project_6_event_leave_one_pull_request():
    b = board.for_repo(P6[0])
    for _ in range(2):
        ex = Ex()
        ex.request_pull = None  # the real request file
        run('projects_v2_item', move(board.TRIAGE, board.BACKLOG, b), ex)
    due = p6merge.pull_due_path()
    assert due.exists() and [f.name for f in due.parent.iterdir() if f.name.startswith(due.name)] == [due.name]
    assert 'new work to start' in due.read_text()


# -- acceptance: the event alone starts the fill ---------------------------------------------------

@pytest.mark.parametrize('event', ['move', 'added', 'label'])
def test_each_project_6_event_makes_the_next_daemon_tick_pull(event, monkeypatch):
    """No other event: swarm-promoted's next look (p6_pull, every second) runs the Backlog pull."""
    monkeypatch.setattr(p6merge, 'PULL_EVERY', 300)  # the timed pull is not due in this test
    b = board.for_repo(P6[0])
    runs = []
    p = P.Promoter(g={'gql': None})

    def tick(now):
        p.p6_pull(now=now, thread=False, live=lambda: 1, pull=lambda why: runs.append(why) or True)
    tick(1000)  # the timed pull ran just now
    runs.clear()
    tick(1000 + 20)
    assert runs == []  # nothing asks for a pull
    ex = Ex()
    ex.request_pull = None
    payload = {'move': lambda: move(board.TRIAGE, board.BACKLOG, b, who=MINBOT),
               'added': lambda: move(ADDED, board.BACKLOG, b, who=WORKFLOW),
               'label': lambda: labeled(P6[0])}[event]()
    run('issues' if event == 'label' else 'projects_v2_item', payload, ex)
    tick(1000 + 40)
    assert len(runs) == 1 and 'asked for' in runs[0] and 'timed' not in runs[0]


@pytest.mark.parametrize('event', ['move', 'added', 'label'])
def test_each_project_4_event_queues_the_flagged_cascade(event, monkeypatch, tmp_path):
    """The existing debounced path: the rerun flag, then `swarm-advance --cascade --if-flagged`
    in the queue that swarm-promoted drains."""
    from tangentswarm import gatelock
    flags, queued = [], []
    monkeypatch.setattr(advance, 'queue_cascade', advance_queue_cascade)  # the suite replaces it
    monkeypatch.setattr(advance, 'flag_rerun', lambda by='': flags.append(by))
    monkeypatch.setattr(gatelock, 'enqueue', lambda argv, by='', qdir=None, after=None: queued.append(argv[1:]))
    ex = Ex()
    ex.cascade_fn = None  # the real advance.queue_cascade
    payload = {'move': lambda: move(board.TRIAGE, board.BACKLOG, board.DEFAULT, who=MINBOT),
               'added': lambda: move(ADDED, board.BACKLOG, board.DEFAULT, who=WORKFLOW),
               'label': lambda: labeled(P4)}[event]()
    run('issues' if event == 'label' else 'projects_v2_item', payload, ex)
    assert queued == [['--cascade', '--if-flagged']] and len(flags) == 1 and 'swarm-webhook' in flags[0]
